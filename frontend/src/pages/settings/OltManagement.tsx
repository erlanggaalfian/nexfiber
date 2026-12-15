import { HardDrives, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, Fragment, useEffect, useRef } from "react";
import { useForm, type Resolver } from "react-hook-form";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router";
import * as z from "zod";
import { liveRowById, masterName, snapshotConflict, withinCodePoints } from "../../lib/formSchemas";
import { Bar, MasterListNote, NoticeBanner, PageTitle, PairedTime, TempValue, dashSr, fmt1, fmtAgo, fmtDateTime, nf, oltNameOf, oltOptionLabel, orDashSr, pluralUnit, vendorLabel, isManagerRole, roleIs, oltStatusIs } from "../../components/data";
/* Status koneksi OLT memakai kapsul ui/StatusBadge yang sama dengan
   Daftar OLT Dashboard: bentuk teks polos data.tsx lama membuat status
   OLT yang sama terbaca dua bahasa antarhalaman (putaran 138). */
import { ActivePill, StatusBadge } from "../../components/ui/StatusBadge";
import { CheckField, Drawer, Field, JobTrace, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, blockBreak, cardActions, cardMetaFirst, cardMetaNext, cellSubMono, checkboxClass, focusFirstVisible, retryRestoringFocus, formGrid2, input, monoInput, wrapCenterRow, monoNowrap, toolbarRowCenter, monoRight, mutedText, mutedTextXs, strongBreak, titleSm, errorText, hoverTransition } from "../../components/crud";
import { jobIsDone } from "../../lib/jobs";
import { ConfirmShell, Help, PasswordInput } from "../../components/onu/modals/ModalShell";
import { OltSyncProgressRow } from "../../components/OltSyncProgress";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { SegmentedControl } from "../../components/ui/SegmentedControl";
import { api, apiList, qs, type Job, type Olt, type OltRow } from "../../lib/api";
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
const makeSchema = (edit: OltRow | null) => z.object({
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
  /* Batas 100, kontrol, dan spasi tengah dinilai pada nilai
     ter-trim, karena nilai terkirim memang hasil trim skema ini
     dan max_length/_cli_username backend menilai nilai terkirim
     itu: username sah ber-spasi tepi hasil tempelan lama ditolak
     galat isian padahal bentuk terkirimnya diterima backend
     (putaran 314, pola Name Setup putaran 313). */
  cli_username: z.string().trim().refine(withinCodePoints(100), "Maximum 100 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v), "CLI username must not contain control characters")
    .refine((v) => !/\s/.test(v), "CLI username must not contain spaces"),
  /* Batas backend: password CLI 1024, community 255 sesudah
     strip. Batas 128 lama menolak kredensial sah yang backend
     terima, termasuk community hasil deteksi di atas 128
     karakter (putaran 270). Password spasi-saja ditolak
     backend sebagai kosong di kedua mode; community dinilai
     clean_community (tanpa kontrol, spasi tepi dibuang
     backend sehingga nilai ber-spasi tepi tersimpan berbeda
     dari ketikan, spasi di tengah tetap sah). */
  /* Karakter kontrol ditolak backend di skema dan service
     (putaran 288): kata sandi dimasukkan per baris di prompt
     login, newline di dalamnya tidak pernah bisa cocok apa
     adanya. Spasi tetap sah dan nilai tidak di-strip, jadi
     yang dinilai hanya karakter kontrolnya pada nilai
     mentah. */
  cli_password: z.string().refine(withinCodePoints(1024), "Maximum 1024 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v), "CLI password must not contain control characters")
    .refine((v) => v === "" || v.trim() !== "", "Must not be only spaces"),
  snmp_port: inRange(1, 65535),
  snmp_version: z.enum(["1", "2c"]),
  snmp_community: z.string().refine(withinCodePoints(255), "Maximum 255 characters")
    .refine((v) => v === "" || (v.trim() !== "" && v === v.trim() && !/[\u0000-\u001f\u007f]/.test(v)),
      "Must not contain control characters or leading/trailing spaces"),
  snmp_community_rw: z.string().refine(withinCodePoints(255), "Maximum 255 characters")
    .refine((v) => v === "" || (v.trim() !== "" && v === v.trim() && !/[\u0000-\u001f\u007f]/.test(v)),
      "Must not contain control characters or leading/trailing spaces"),
  max_onu_per_port: inRange(1, 256),
  /* Location dikirim ter-trim: spasi-saja lama tersimpan
     sebagai nilai tak terlihat (putaran 272). Gerbang backend
     location hanya menolak NUL dan >255, jadi lokasi warisan
     berbaris baru bisa tersimpan lewat API; nilai tersimpan
     persis lewat apa adanya dan tidak dikirim saat tak berubah
     supaya suntingan field lain tidak terkunci (putaran 278). */
  /* Batas dan kontrol dinilai pada nilai ter-trim seperti
     terkirimnya; nilai tersimpan warisan dibandingkan ter-trim
     pula supaya lokasi berbaris baru yang tidak berubah tetap
     lewat apa adanya (putaran 314, pola masterName). */
  location: z.string().trim().refine(withinCodePoints(255), "Maximum 255 characters")
    .refine((v) => v === (edit?.location ?? "").trim() || !/[\u0000-\u001f\u007f]/.test(v), "Must not contain control characters or line breaks"),
  is_active: z.boolean(),
});
type Form = z.infer<ReturnType<typeof makeSchema>>;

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
      const result = await zodResolver(makeSchema(edit))(values, context, options);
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
  /* Daftar ini juga sumber baris hidup drawer: konflik
     suntingan bersamaan dinilai dari baris server kini, bukan
     snapshot saat drawer dibuka (putaran 288, pola konflik
     profil TR-069 putaran 285). Penyegaran 15 detik selagi
     drawer edit terbuka supaya baris hidupnya tidak membeku. */
  const oltList = useQuery({
    queryKey: ["olts"],
    queryFn: () => apiList<Olt>("/api/olts"),
    /* Mode buat ikut menyegar (putaran 298): penilaian
       pasangan host+port duplikat membaca daftar yang sama. */
    refetchInterval: 15_000,
  });
  const live = edit ? (oltList.data?.items ?? []).find((o) => o.id === edit.id) ?? null : null;
  const watchedHost = watch("host");
  const watchedCliPort = watch("cli_port");
  /* Pasangan yang dinilai hanya yang berubah dari baris edit
     (buat selalu dinilai): pasangan tak berubah milik baris
     ini sendiri tidak perlu pemeriksaan duplikat, sama seperti
     indeks unik parsial backend. Daftar terpotong, gagal,
     atau belum termuat menahan pasangan berubah dengan sebab
     jujur, pola tabrakan host drawer Detail OLT putaran 285:
     bentuk lama hanya menahan pada duplikat yang terlihat di
     daftar termuat, jadi duplikat di luar potongan lolos
     menjadi konflik umum sesudah kirim (putaran 300). */
  const hostPortChanged = !edit || watchedHost !== edit.host
    || (/^\d+$/.test(watchedCliPort) && Number(watchedCliPort) !== edit.cli_port);
  const hostPortBlock = isOltHost(watchedHost) && /^\d+$/.test(watchedCliPort) && hostPortChanged
    ? oltList.isSuccess && (oltList.data?.items ?? []).some((o) => o.id !== edit?.id
        && o.host === watchedHost && o.cli_port === Number(watchedCliPort))
      ? "An OLT with this IP address and CLI port already exists. Change the IP address or CLI port."
      : oltList.data?.truncated
        ? `The OLT list is incomplete (first ${nf.format(oltList.data.items.length)} of ${nf.format(oltList.data.total ?? 0)} loaded), so this IP address and CLI port cannot be checked for duplicates yet.`
        : !oltList.data
          ? oltList.isError
            ? "The OLT list failed to load, so this IP address and CLI port cannot be checked for duplicates yet."
            : "The OLT list has not loaded yet, so this IP address and CLI port cannot be checked for duplicates yet."
          : undefined
    : undefined;

  const nameDup = oltList.isSuccess && watchedName.trim() !== ""
    ? (oltList.data?.items ?? []).find((o) => o.id !== edit?.id && o.name === watchedName.trim())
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
    /* PATCH hanya field yang berubah (OltUpdate PatchModel):
       kiriman penuh lama menilai ulang nilai tersimpan dan
       menimpa suntingan bersamaan; location dibandingkan
       ter-trim supaya lokasi warisan berbaris baru yang tidak
       disentuh tidak terkirim (putaran 278). */
    if (edit) {
      if (out.name === edit.name) delete out.name;
      if (out.cli_protocol === edit.cli_protocol) delete out.cli_protocol;
      if (out.cli_port === edit.cli_port) delete out.cli_port;
      if (out.snmp_port === edit.snmp_port) delete out.snmp_port;
      if (out.snmp_version === edit.snmp_version) delete out.snmp_version;
      if (out.max_onu_per_port === edit.max_onu_per_port) delete out.max_onu_per_port;
      if (f.location === (edit.location ?? "").trim()) delete out.location;
      if (f.host === edit.host) delete out.host;
    }
    // Username CLI hanya dikirim bila diisi: daftar OLT kini
    // memaskernya, jadi nilai daftar tidak boleh menjadi isian awal.
    if (f.cli_username.trim()) out.cli_username = f.cli_username.trim();
    // Model menentukan driver per model dan bisa dikoreksi saat
    // edit (backend memvalidasi pasangan vendor/model seperti
    // buat, lalu sinkron ulang dengan driver yang benar).
    // Model tak berubah tidak dikirim untuk vendor apa pun:
    // pengisian tanpa syarat lama (penghapusnya berjalan sebelum
    // model terisi) menilai ulang model warisan di luar registry
    // menjadi 501 pada simpan field lain (putaran 282, melengkapi
    // penjaga vendor non-ZTE putaran 272).
    if (!(edit && f.model === edit.model)) out.model = f.model;
    // Rahasia hanya dikirim bila diisi; kosong saat edit = kredensial lama dipertahankan.
    for (const k of ["cli_password", "snmp_community", "snmp_community_rw"] as const) {
      if (f[k]) out[k] = f[k];
    }
    // Aktif hanya dikirim saat edit dan berubah (OLT baru selalu aktif); menonaktifkan menghentikan
    // sinkron, mengaktifkan kembali memulai ulang rantai sinkron di backend.
    if (edit && f.is_active !== edit.is_active) out.is_active = f.is_active;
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
  /* Penanda percobaan deteksi (putaran 292, pola GPS Authorize
     putaran 290): probe.reset() hanya melepas observer dan
     tidak menghentikan onSuccess mutasi yang sedang berjalan,
     jadi hasil deteksi untuk host/kredensial lama tetap
     menimpa isian sesudah operator mengubahnya selagi deteksi
     berjalan. Suntingan isian yang dinilai deteksi dan isian
     community manual menaikkan penandanya; hasil basi dibuang. */
  const probeAttemptRef = useRef(0);
  const probe = useMutation({
    mutationFn: async () => {
      const attempt = ++probeAttemptRef.current;
      const f = getValues();
      const r = await api<{ community: string; community_rw: string | null; created: boolean; verified: boolean; verified_rw: boolean | null }>("/api/olts/probe-snmp-community", {
        method: "POST",
        json: {
          host: f.host, vendor: edit?.vendor ?? "zte", model: f.model,
          cli_protocol: f.cli_protocol, cli_port: Number(f.cli_port),
          cli_username: f.cli_username, cli_password: f.cli_password,
          snmp_port: Number(f.snmp_port), snmp_version: f.snmp_version,
        },
      });
      return { r, attempt };
    },
    onSuccess: ({ r, attempt }) => {
      if (attempt !== probeAttemptRef.current) return;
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
        probeAttemptRef.current += 1;
        probeRef.current.reset();
        setProbeNote(null);
      }
      /* Koreksi manual community ditangani di onChange
         PasswordInput-nya (putaran 292), bukan di langganan
         ini: setValue hasil deteksi sendiri melewati
         langganan yang sama dan akan menghapus nota
         keberhasilannya sendiri. */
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

  /* Dirty dinilai dari body efektif terkirim, bukan teks mentah
     RHF: port "022", nama ber-spasi tepi, dan community sama
     dengan simpanan lama menyalakan Save untuk PATCH kosong yang
     tertutup seolah tersimpan (putaran 282, pola body efektif
     F281-22). Nilai dinilai ter-trim seperti hasil parse skema
     saat kirim. */
  const watchedValues = watch();
  const effectiveDirty = edit
    ? Object.keys(body({ ...watchedValues, name: watchedValues.name.trim(), location: watchedValues.location.trim(), cli_username: watchedValues.cli_username.trim() })).length > 0
    : formState.isDirty;
  /* Konflik suntingan bersamaan (putaran 288): field dalam
     payload efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. Kredensial
     write-only dan termasker tidak dibandingkan. */
  const oltStr = (o: Olt) => ({
    name: o.name, host: o.host, model: o.model,
    cli_protocol: o.cli_protocol, cli_port: String(o.cli_port),
    snmp_port: String(o.snmp_port), snmp_version: o.snmp_version,
    max_onu_per_port: String(o.max_onu_per_port),
    location: (o.location ?? "").trim(), is_active: String(o.is_active),
  });
  const conflict = (() => {
    if (!edit || !live) return false;
    const trimmed = { ...watchedValues, name: watchedValues.name.trim(), location: watchedValues.location.trim(), cli_username: watchedValues.cli_username.trim() };
    const payloadKeys = Object.keys(body(trimmed));
    const numStr = (v: string) => (/^\d+$/.test(v.trim()) ? String(Number(v.trim())) : v.trim());
    return snapshotConflict(oltStr(edit), {
      name: trimmed.name, host: watchedValues.host, model: watchedValues.model,
      cli_protocol: watchedValues.cli_protocol, cli_port: numStr(watchedValues.cli_port),
      snmp_port: numStr(watchedValues.snmp_port), snmp_version: watchedValues.snmp_version,
      max_onu_per_port: numStr(watchedValues.max_onu_per_port),
      location: trimmed.location, is_active: String(watchedValues.is_active),
    }, oltStr(live), (k) => payloadKeys.includes(k));
  })();

  /* Baris edit yang hilang dari daftar penuh (dihapus dari
     tempat lain selagi drawer terbuka) dinyatakan dan menahan
     simpan: bentuk lama PATCH baris yang sudah tidak ada dan
     berakhir galat umum di kaki drawer, tanpa banner konflik
     karena baris hidupnya kosong (putaran 294, pola dialog
     hapus putaran 290). Daftar terpotong tidak menilai hilang:
     baris di luar potongan memang tidak terlihat. */
  const editGone = !!edit && oltList.isSuccess && !oltList.data?.truncated && !live;
  const goneBlock = editGone
    ? "This OLT no longer appears in the list. Close this drawer and check the list again."
    : undefined;
  /* Baris edit yang belum bisa dinilai hidupnya (daftar
     belum termuat, gagal, atau terpotong tanpa baris ini)
     menahan simpan field apa pun (putaran 300): penjaga
     host+port hanya menilai pasangan berubah, jadi edit
     nama/lokasi/kredensial lama lolos PATCH ke baris yang
     mungkin sudah terhapus atau berubah tanpa banner
     konflik. Baris hidup yang ditemukan di daftar terpotong
     tetap terverifikasi. */
  const editUnverified = !!edit && !live && !editGone
    && (oltList.isPending || oltList.isError || !!oltList.data?.truncated);
  /* Sebab kaki hanya yang belum tampil (putaran 590, pola
     speed profile putaran 589): baris hilang dan belum
     terverifikasi tampil sebagai banner, duplikat host+port
     sebagai galat isian IP Address, jadi kaki tinggal
     keadaan belum berubah. Penahan Save tetap rantai penuh
     goneBlock, unverifiedBlock, dan hostPortBlock. */
  const footerBlock = edit && !effectiveDirty ? "No changes to save yet." : undefined;
  const unverifiedBlock = editUnverified
    ? oltList.isError
      ? "The OLT list failed to load, so this OLT could not be verified yet. Retry loading it before saving."
      : oltList.data?.truncated
        ? "The OLT list is incomplete and this OLT is not in the loaded rows, so it could not be verified yet."
        : "The OLT list has not loaded yet, so this OLT could not be verified yet."
    : undefined;

  return (
    <Drawer
      /* Nama OLT boleh berulang (host yang membedakan): judul
         drawer OLT senama berhost seperti pemilih OLT lain
         (putaran 324, pola label berhost putaran 318). */
      title={edit ? `Edit ${oltOptionLabel(oltList.data?.items ?? [], edit, !!oltList.data?.truncated)}` : "Add OLT"}
      onClose={onClose}
      dirty={effectiveDirty}
      disabled={(edit ? !effectiveDirty : false) || !!goneBlock || !!unverifiedBlock || !!hostPortBlock}
      disabledReason={footerBlock}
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
            const { r, attempt } = await probe.mutateAsync();
            /* Isian berubah selagi deteksi simpan berjalan:
               community hasil deteksi menilai isian lama,
               jadi simpan berhenti dan operator meninjau
               ulang formulirnya (putaran 292). */
            if (attempt !== probeAttemptRef.current) {
              setProbeNote({ text: "The form changed while detection was running, so the detected community was not applied. Review the form and save again.", warn: true });
              return;
            }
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
      /* Sibuk drawer ini dua fase: deteksi community (tombol
         Detect mandiri, atau fase deteksi di awal Save mode
         otomatis) dan simpan itu sendiri. Label bawaan
         DrawerShell Saving… membuat deteksi mandiri terbaca
         seolah OLT sedang disimpan padahal belum ada yang
         terkirim ke server aplikasi, jadi fase deteksi
         menyebut dirinya Detecting… seperti tombol Detect
         di badan drawer (putaran 387). */
      busyLabel={save.isPending ? "Saving…" : "Detecting…"}
      error={save.error?.message}
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This OLT no longer appears in the list. It may have been deleted while you were editing; close this drawer and check the list again.</NoticeBanner>}
      {editUnverified && (
        <NoticeBanner tone="warn" role="status" flex className="mb-4">
          {unverifiedBlock}
          <Button size="sm" variant="secondary" aria-label="Try Again loading the OLT list" onClick={(e) => void retryRestoringFocus(() => oltList.refetch(), e.currentTarget.closest('form, [role="dialog"]'))} busy={oltList.isFetching}>Try Again</Button>
        </NoticeBanner>
      )}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This OLT changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="Name" required error={formState.errors.name?.message}
             hint={nameDup ? `Another OLT already uses this name (${nameDup.host}). Names can repeat; the host tells them apart.` : undefined}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: WNG" {...register("name")} />
      </Field>
      {/* Pemeriksaan duplikat nama dan host+port di atas menilai
          daftar OLT termuat; daftar terpotong plafon master
          (putaran 286) tidak boleh mengaku pemeriksaan itu
          menilai seluruh OLT. Backend tetap penegak terakhir. */}
      <MasterListNote list={oltList.data} noun="OLTs" hint="Saving a changed IP address or CLI port waits until the full OLT list loads, so duplicates beyond the loaded rows are not missed." variant="inline" className="mb-3.5" />
      <Field label="Location" error={formState.errors.location?.message}>
        <input className={input} autoComplete="off" placeholder="Example: Wonogiri" {...register("location")} />
      </Field>
      <Field label="IP Address" required error={formState.errors.host?.message ?? hostPortBlock}
             hint={legacyHost && watchedHost === legacyHost ? "This saved host is not an IPv4 address. It stays unchanged unless you replace it with a valid IPv4 address." : undefined}>
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" placeholder="Example: 192.168.1.2" {...register("host")} />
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
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder={edit ? "Saved, not shown" : "Example: admin"} {...register("cli_username")} />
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
          onChange={(m) => { probeAttemptRef.current += 1; setCommunityMode(m); setProbeNote(null); probe.reset(); }}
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
              {/* Sebab terhalang vendor/host tidak sah masuk nama
                  aksesibel (putaran 331): petunjuk di bawah hanya
                  menampung isian kosong, jadi tombol terhalang
                  vendor non-ZTE atau host terisi tetapi tidak sah
                  lama bernama polos tanpa sebab, satu-satunya
                  tombol blocked rute fokus tanpa kualifikasi. */}
              <Button blocked={!!vendorBlock || !isOltHost(watch("host")) || !watch("cli_username") || !watch("cli_password")}
                      aria-label={probe.isPending ? "Detecting… (Detect from device)" : vendorBlock ? `Detect from device (${vendorBlock})` : watch("host") && !isOltHost(watch("host")) ? "Detect from device (enter a valid IPv4 address first)" : undefined}
                      aria-describedby={!probe.isPending && (!watch("host") || !watch("cli_username") || !watch("cli_password")) ? "olt-probe-hint" : undefined}
                      disabled={probe.isPending} busy={probe.isPending}
                      onClick={async () => {
                        const f = getValues();
                        /* Sebab vendor sudah petunjuk isian OLT
                           Type, nota deteksi yang sama persis
                           menduplikasinya (putaran 596): klik
                           menandai isian itu seperti Check
                           connection di bawah, galatnya
                           menggantikan petunjuknya. */
                        if (vendorBlock) { setError("model", { message: vendorBlock }); focusFirstInvalid(); return; }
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
                           ber-spasi, kata sandi CLI berkarakter
                           kontrol putaran 288) dinilai skema dulu:
                           deteksi lama mengirimnya apa adanya
                           menjadi galat 422 umum yang tidak
                           menunjuk isiannya (putaran 266). */
                        if (!(await trigger(["host", "cli_port", "snmp_port", "cli_username", "cli_password", "model"]))) {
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
                       /* Koreksi manual membatalkan deteksi berjalan
                          dan nota deteksi sebelumnya (putaran 292). */
                       onChange={(v) => { probeAttemptRef.current += 1; setProbeNote(null); setValue("snmp_community", v, { shouldValidate: true, shouldDirty: true }); }} />
      </Field>
      <Field label={edit ? "SNMP Community (write) (leave empty to keep)" : "SNMP Community (write)"}
             error={formState.errors.snmp_community_rw?.message}>
        <PasswordInput label="SNMP Community (write)" value={watch("snmp_community_rw") ?? ""}
                       placeholder={communityMode === "auto" ? (edit ? "Filled in after Detect" : "Filled in on Save or Detect") : undefined}
                       onChange={(v) => { probeAttemptRef.current += 1; setProbeNote(null); setValue("snmp_community_rw", v, { shouldValidate: true, shouldDirty: true }); }} />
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
        {/* Sebab terhalang vendor/host tidak sah masuk nama
            aksesibel seperti Deteksi di atas (putaran 331). */}
        <Button blocked={!!vendorBlock || !isOltHost(watch("host")) || !watch("snmp_community")} aria-label={test.isPending ? "Checking… (Check connection)" : vendorBlock ? `Check connection (${vendorBlock})` : watch("host") && !isOltHost(watch("host")) ? "Check connection (enter a valid IPv4 address first)" : undefined} aria-describedby={!watch("snmp_community") ? "olt-test-hint" : undefined} disabled={test.isPending} busy={test.isPending}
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

/** Hapus: diblok bila masih ada ONU kecuali nama OLT diketik ulang (PRD 3.4.8).
 *  `olt` adalah baris hidup daftar (putaran 290): nama yang
 *  diketik dan kebutuhan ketik-nama dinilai dari nama serta
 *  hitungan ONU terkini, bukan potret klik; `gone` berarti
 *  barisnya sudah tidak ada di daftar hidup. */
function DeleteDialog({ olt, label, gone, onClose }: { olt: OltRow; label: string; gone: boolean; onClose: () => void }) {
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
      /* Judul berhost untuk OLT senama: ketik-nama di bawah
         menilai nama polos, jadi judulnya yang memastikan
         OLT mana yang akan dihapus (putaran 324). */
      title={`Delete ${label}?`}
      body={gone
        ? "This OLT no longer appears in the list. Close this dialog and check the list again."
        : needsName
        ? `${nf.format(olt.onu_count)} ${pluralUnit("ONU", olt.onu_count)} will also be deactivated in the application; the device is not touched.`
        : "The OLT will be deleted from the application; the device is not touched."}
      action="Delete" dirty={needsName && typed !== ""}
      onConfirm={() => del.mutate()}
      onClose={onClose}
      error={del.isError ? del.error.message : undefined}
      busy={del.isPending}
      /* Baris hilang sudah kalimat badan dan ketik nama sudah
         petunjuk serta galat isiannya, sebab kaki yang sama
         dibuang (putaran 594). */
      disabled={gone || (needsName && typed !== olt.name)}
    >
      {needsName && !gone && (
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
              spellCheck={false} autoCapitalize="none" autoCorrect="off"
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
  /* Pencarian hidup di alamat seperti Unconfigured (putaran 272):
     kembali dari Detail OLT dan refresh lama membuang pencarian,
     dan daftar tersaring tidak bisa di-deep-link. Batas backend
     /api/olts/rows: search maksimal 100 karakter per code point;
     q berkarakter kontrol dibuang per karakter seperti sanitasi
     q Configured/Logs (putaran 280). */
  const [params, setParams] = useSearchParams();
  const rawQ = params.get("q") ?? "";
  const q = [...rawQ].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 100).join("");
  /* Halaman ikut hidup di alamat (whitelist {q, page}):
     kembali dari Detail OLT dan refresh lama mengembalikan ke
     halaman 1 walau pencariannya bertahan (putaran 282). */
  const rawPage = Number(params.get("page"));
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  const setPage = (v: number) => {
    const p = new URLSearchParams();
    if (q !== "") p.set("q", q);
    if (v > 1) p.set("page", String(v));
    setParams(p, { replace: true });
  };
  const setQ = (v: string) => {
    const p = new URLSearchParams();
    if (v !== "") p.set("q", v);
    setParams(p, { replace: true });
  };
  /* Alamat dibangun ulang dari whitelist {q, page} saja: kunci
     asing dan duplikat ikut dibuang supaya alamat tidak mengaku
     saringan yang tidak diterapkan halaman (putaran 276, pola
     Graph Data putaran 275). */
  useEffect(() => {
    const clean = new URLSearchParams();
    if (q !== "") clean.set("q", q);
    if (params.get("page") !== null) clean.set("page", String(page));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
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
  const openRemove = (o: OltRow) => setRemove(o);
  const isSuper = roleIs(me.role, "superadmin");
  const allowed = isManagerRole(me.role);
  const olts = useQuery({
    queryKey: ["olts", "rows", q.trim()],
    /* apiList, bukan api polos (putaran 300): /api/olts/rows
       berplafon MASTER_LIST_MAX sejak putaran 296 backend dan
       totalnya di header X-Total-Count; bentuk polos lama
       membuang total itu sehingga hitungan judul membaca
       baris termuat sebagai seluruh daftar dan dialog hapus
       memvonis hilang dari daftar yang mungkin terpotong. */
    queryFn: () => apiList<OltRow>(`/api/olts/rows${qs({ search: q.trim() })}`),
    enabled: allowed,
    /* Daftar menyegar semenit (putaran 300): status koneksi
       dan hitungan online lama membeku sampai fokus jendela;
       dialog hapus mempercepatnya ke 15 detik. */
    refetchInterval: remove ? 15_000 : 60_000,
  });
  /* Try Again TableCard yang berhasil melepas keadaan galat
     atau banner basi dari DOM bersama tombol yang terfokus,
     jadi fokus jatuh ke body tepat saat daftar pulih; pindah
     ke isian cari, kontrol pertama halaman yang sama dengan
     tujuan Clear search, ditunda satu frame; Try Again yang
     gagal lagi tetap dipulihkan Button ke tombolnya sendiri
     (pola Speed Profile putaran 506). */
  const retryOlts = async () => {
    const r = await olts.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  const removeLive = remove ? liveRowById(olts.data?.items, remove.id) : undefined;
  /* Vonis hilang dinilai dari daftar tak tersaring, bukan
     daftar pencarian (putaran 300): OLT yang diganti namanya
     operator lain hingga keluar dari saringan pencarian
     lama terbaca hilang padahal masih ada. Daftar pencarian
     tetap sumber hitungan dialog; vonis hanya dari daftar
     utuh tak tersaring yang menyegar selagi dialog terbuka. */
  const oltsAll = useQuery({
    queryKey: ["olts"],
    queryFn: () => apiList<Olt>("/api/olts"),
    enabled: allowed && !!remove,
    refetchInterval: remove ? 15_000 : false,
  });
  const removeGone = !!remove && oltsAll.isSuccess && !oltsAll.data?.truncated
    && !(oltsAll.data?.items ?? []).some((o) => o.id === remove.id);
  const removeShown = removeLive ?? remove;
  // Cek koneksi per baris = job ke worker (DESIGN 13: aksi ke OLT tidak pernah sinkron).
  // Target baris yang diklik disimpan supaya label tombolnya saja yang berubah
  // menjadi "Mengecek…" — tombol baris lain tetap mati selama mutasi bersama
  // berjalan (mencegah dua job bersamaan), tapi tidak lagi mati tanpa penjelasan.
  const [recheckTarget, setRecheckTarget] = useState<number | null>(null);
  /* Job cek koneksi ditelusuri (putaran 292, pola push Speed
     Profile putaran 282): bentuk lama hanya menandai tombol
     selagi POST pembuatan job berjalan, lalu tombol menyala
     lagi tanpa jejak apa pun selagi jobnya berjalan di OLT,
     sehingga klik kedua mengantrekan job ganda dan hasil job
     pertama tidak pernah terlihat di halaman ini. */
  /* Jejak cek ditambahkan, bukan digantikan (putaran 294,
     pola jejak pindai Unconfigured putaran 272): bentuk satu
     job lama membuat cek OLT kedua melepas JobTrace job
     pertama dari DOM dan menyalakan lagi tombol OLT pertama
     selagi jobnya masih berjalan, sehingga klik berikutnya
     mengantrekan cek ganda. Status berjalan dibaca dari cache
     query job yang sama dengan JobTrace (kunci ["jobs", id]). */
  const [recheckJobs, setRecheckJobs] = useState<{ jobId: number; oltId: number }[]>([]);
  const recheck = useMutation({
    mutationFn: (olt: OltRow) => api<{ job_id: number }>(`/api/olts/${olt.id}/test`, { method: "POST" }),
    onSuccess: (r, olt) => { setRecheckTarget(null); setRecheckJobs((prev) => [...prev.filter((s) => s.jobId !== r.job_id), { jobId: r.job_id, oltId: olt.id }]); qc.invalidateQueries({ queryKey: ["olts"] }); },
    onError: () => setRecheckTarget(null),
  });
  const recheckJobStates = useQueries({
    queries: recheckJobs.map((s) => ({
      queryKey: ["jobs", s.jobId],
      queryFn: () => api<Job>(`/api/jobs/${s.jobId}`),
      retry: false,
      refetchInterval: (q: { state: { error: unknown; data?: Job } }) =>
        q.state.error || (q.state.data && jobIsDone(q.state.data.status)) ? false as const : 3000,
    })),
  });
  /* Status job yang gagal dibaca bukan bukti job selesai
     (putaran 300): bentuk lama mengecualikan isError dari
     penilaian berjalan sehingga tombol menyala lagi dan klik
     kedua mengantrekan cek ganda selagi job lama mungkin
     masih berjalan; JobTrace-nya sendiri menyatakan galat
     dengan Try Again. */
  const recheckRunningFor = (oltId: number) => recheckJobs.some((s, i) =>
    s.oltId === oltId && !(recheckJobStates[i]?.data && jobIsDone(recheckJobStates[i].data.status)));
  const recheckUnknownFor = (oltId: number) => recheckJobs.some((s, i) =>
    s.oltId === oltId && recheckJobStates[i]?.isError && !(recheckJobStates[i]?.data && jobIsDone(recheckJobStates[i].data.status)));
  /* Jejak dibatasi enam hanya dengan membuang job yang
     sudah DONE tertua (putaran 300): slice(-6) lama membuang
     jejak tertua apa pun statusnya, jadi cek ketujuh melepas
     JobTrace job yang masih berjalan dan menyalakan lagi
     tombol OLT-nya. */
  useEffect(() => {
    if (recheckJobs.length <= 6) return;
    const doneIdx = recheckJobs.findIndex((_s, i) => recheckJobStates[i]?.data && jobIsDone(recheckJobStates[i].data.status));
    if (doneIdx >= 0) setRecheckJobs((prev) => prev.filter((_, i) => i !== doneIdx));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recheckJobs, recheckJobStates]);
  const recheckBusyFor = (o: OltRow) =>
    (recheckTarget === o.id && recheck.isPending) || recheckRunningFor(o.id);
  const recheckLabel = (o: OltRow) =>
    recheckBusyFor(o) ? "Checking…" : "Check connection";
  /* Label identitas OLT berhost bila senama (putaran 324):
     nama OLT boleh berulang dan host yang membedakannya
     (petunjuk drawer), jadi nama aksesibel tombol, kartu,
     tautan baris, banner, dan dialog hapus memakai label
     yang sama dengan pemilih OLT halaman lain; teks nama
     terlihat tetap polos karena kolom IP di sebelahnya. */
  const oltLabelOf = (o: OltRow) => oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated);
  /* OLT nonaktif ditolak backend untuk antre job manual
     (get_olt_for_action): tombolnya terhalang beralasan, bukan
     mengirim job yang pasti konflik (putaran 266). */
  /* Sibuk diawali Checking… seperti teks terlihatnya, sasaran
     OLT tetap ikut (putaran 353). */
  const recheckAria = (o: OltRow) => recheckBusyFor(o)
    ? `Checking… connection for ${oltLabelOf(o)}`
    : !o.is_active
    ? `Check connection for ${oltLabelOf(o)} (OLT is inactive; enable it first)`
    : recheckUnknownFor(o.id)
      ? `Check connection for ${oltLabelOf(o)} (the previous check status could not be read; retry reading it first)`
      : recheckRunningFor(o.id)
      ? `Check connection for ${oltLabelOf(o)} (a connection check is already running)`
      : recheck.isPending && recheckTarget !== o.id
        ? `Check connection for ${oltLabelOf(o)} (waiting for another OLT connection check to finish)`
        : `Check connection for ${oltLabelOf(o)}`;
  // Lebar persen total 100 seperti tabel lain (audit 2026-12-03): layout
  // auto membuat kolom renggang mengikuti isi terpanjang. Pemilik hanya
  // untuk superadmin, jadi lebar Nama OLT menyesuaikan.
  const columns = [
    { label: "OLT Name", className: isSuper ? "w-[8%] 2xl:w-[7%]" : "w-[10%] xl:w-[9%]" },
    { label: "IP Address", className: isSuper ? "w-[10%] text-right 2xl:w-[9%]" : "w-[11%] text-right 2xl:w-[10%]" },
    { label: "Type", className: isSuper ? "hidden w-[8%] xl:table-cell 2xl:w-[5%]" : "hidden w-[10%] xl:table-cell 2xl:w-[7%]" },
    ...(isSuper ? [{ label: "Owner", className: "w-[9%] xl:w-[8%] 2xl:w-[6%]" }] : []),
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
       2xl 20% di bawah. Di 2xl kini 14/15% (putaran 275):
       tangkapan sesudah 274 membuktikan Actions 20% masih
       menurunkan Delete ke baris kedua di 1600px, jadi 1%
       lagi dari kolom ini (segmen LOS tetap bisa turun baris
       jujur lewat flex-wrap selnya) dan 1% dari Type 2xl
       membiayai Actions 22% di bawah. Di 2xl kini 17% kedua
       peran (putaran 417): probe DOM 1600px membuktikan sel
       14% superadmin hanya 190px kolom dan 162px isi sesudah
       bantalan 28px, di bawah kebutuhan bar 36px + celah +
       hitungan ribuan "1,923/2,089" + celah + "19 LOS"
       sekitar 194px, jadi segmen LOS OLT terbesar selalu
       turun baris dan tinggi baris tidak seragam (tangkapan
       417); taksiran lama membandingkan kebutuhan isi dengan
       lebar kolom tanpa bantalan. Dananya IP 2xl -1% (isi IP
       12 karakter mono muat di 9/10%), Type 2xl -1% (isi
       ZTE/model memang membungkus dua baris), dan Owner 2xl
       -1% superadmin (nama pemilik membungkus apa adanya);
       jumlah 2xl tetap 100% kedua peran. */
    { label: "ONUs Online", className: isSuper ? "w-[14%] text-right 2xl:w-[17%]" : "w-[16%] text-right 2xl:w-[17%]" },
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
       Temperature 2xl 9% di atas dan Type superadmin 2xl
       (kini 6% sejak putaran 275, isi "ZTE C320" membungkus
       dua baris tanpa meninggikan baris PairedTime);
       ONUs Online dan Actions 2xl diseimbangkan lagi pada
       putaran 274 (lihat komentar Actions) tanpa mengubah
       lebar sel ini.
       Di xl ke bawah tanggal tetap membungkus sesudah koma
       secara jujur (PairedTime memang dirancang patah di sana),
       karena 15% yang dibutuhkan tabel ±1200px hanya bisa
       diambil dari ONUs Online sampai bar dan hitungannya ikut
       turun baris. Jumlah 2xl tetap 100% kedua peran. */
    { label: "Last Sync", className: isSuper ? "w-[12%] text-right 2xl:w-[13%]" : "w-[13%] text-right" },
    // Aksi 20% di bawah xl, 18% di xl, 22% di 2xl: tiga
    // tombolnya (Edit, Check connection, Delete) terukur ±270px
    // pada tangkapan sesudah putaran 248, bukan ±210px taksiran
    // putaran 63, sehingga 15% lama di 2xl (±214px) membuat
    // baris aksi nowrap mendorong Edit menimpa Last Sync. 18%
    // 2xl (±244px pada tabel ±1356px layar 1600px) ternyata
    // masih di bawah ±270px sehingga Delete selalu turun baris
    // kedua dan baris tabel meninggi (tangkapan sebelum 274);
    // 20% 2xl (±271px kolom, ±243px isi sesudah bantalan sel
    // 28px) pun masih menurunkan Delete (tangkapan sesudah
    // 274): kebutuhan isinya ±261px (tiga tombol px-3 + dua
    // celah), bukan ±270px kolom. 22% 2xl (±298px kolom,
    // ±270px isi) menampungnya sebaris dengan sisa ±9px,
    // dananya dari ONUs Online 2xl −1% dan Type 2xl −1%
    // (isi "ZTE C320" membungkus dua baris di 6% superadmin
    // tanpa meninggikan baris yang sudah dua baris oleh
    // PairedTime; admin 8% tetap satu baris). Baris aksinya
    // nowrap mulai 2xl (lebar tabel tetap di batas wadah
    // 1440px sehingga tidak ada lebar 2xl yang lebih sempit)
    // dan tetap membungkus sebagai penjaga di xl ke bawah.
    // Tipe dan Temperature tampil mulai xl; di bawah itu
    // ruangnya untuk bar ONU online dan Aksi, nilainya tetap
    // ada di kartu di bawah lg dan di Detail OLT.
    { label: "Actions", className: "w-[20%] text-right xl:w-[18%] 2xl:w-[22%]" },
  ];
  /* Status OLT nonaktif membeku sejak penonaktifan (bisa
     online dari berminggu-minggu lalu): terhubung hanya
     dinilai dari OLT aktif berstatus online, cermin gerbang
     known Dashboard putaran 266-272. OLT nonaktif dinyatakan
     segmen tersendiri supaya hitungannya tetap menjumlah
     jujur (putaran 314). */
  const connected = (olts.data?.items ?? []).filter((o) => o.is_active && oltStatusIs(o.status, "online")).length;
  const inactive = (olts.data?.items ?? []).filter((o) => !o.is_active).length;

  // Daftar OLT terpaginasi 20 per halaman seperti daftar settings
  // lain; hitungan terdaftar/terhubung di judul tetap dari daftar
  // penuh hasil pencarian, bukan dari halaman ini.
  const PAGE_SIZE = 20;
  const allRows = olts.data?.items ?? [];
  /* Segmen tidak terhubung subjudul hanya tampil bila ada
     (putaran 480, pola segmen inactive di bawahnya): keadaan
     sehat semua terhubung lama selalu membaca "3 registered
     · 3 connected · 0 not connected" di desktop dan mobile,
     segmen nolnya murni keramaian karena selisihnya sudah
     terbaca dari dua segmen pertama. Bila ada yang tidak
     terhubung segmennya tetap tampil dengan hitungannya. */
  const notConnected = allRows.length - connected - inactive;
  const serverTotal = olts.data?.total ?? allRows.length;
  const pages = Math.max(1, Math.ceil(allRows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = allRows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  /* Alamat disamakan ke halaman tampil (putaran 300): sesudah
     baris terakhir halaman akhir terhapus, tampilan terjepit
     ke halaman sebelumnya tetapi URL lama tetap mengaku
     halaman yang tidak ditampilkan. */
  useEffect(() => {
    if (olts.isSuccess && page > pages) setPage(safePage);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [olts.isSuccess, page, pages]);

  // Peran User tidak punya halaman ini (PRD 3.7); backend juga menolak 403.
  if (!allowed) return <Navigate to="/" replace />;

  const addButton = (
    <Button variant="fiber" data-add-olt aria-haspopup="dialog" aria-expanded={drawer !== null && drawer.edit === null} onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add OLT</Button>
  );
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian aktif bukan
   * keadaan kosong sungguhan: teks kosong menyatakan tidak ada yang
   * cocok dan tombol judul tetap tampil. */
  const searching = q.trim() !== "";
  const isEmpty = olts.isSuccess && allRows.length === 0 && !searching;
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
                     ? <><span className="font-mono-num">{nf.format(serverTotal)}</span> {pluralUnit("OLT", serverTotal)} {serverTotal === 1 ? "matches" : "match"} the search.{olts.data?.truncated ? <> First <span className="font-mono-num">{nf.format(allRows.length)}</span> loaded.</> : null}</>
                     : <MetaSegments segments={olts.data?.truncated ? [
                         <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(serverTotal)}</span> {pluralUnit("OLT", serverTotal)} registered</span>,
                         <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(connected)}</span> connected among the first <span className="font-mono-num">{nf.format(allRows.length)}</span> loaded</span>,
                       ] : [
                         <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(serverTotal)}</span> {pluralUnit("OLT", serverTotal)} registered</span>,
                         <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(connected)}</span> connected</span>,
                         ...(notConnected > 0 ? [<span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(notConnected)}</span> not connected</span>] : []),
                         ...(inactive > 0 ? [<span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(inactive)}</span> inactive</span>] : []),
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
        {/* Cakupan cari menyebut medan backend sebenarnya (nama,
            host, model): "type" lama terbaca vendor/tipe padahal
            pencarian "ZTE" tidak pernah cocok, yang dicari modelnya
            (putaran 347, pola cakupan cari putaran 346). */}
        <SearchField value={searchText} onChange={setSearchText} maxLength={100}
                     placeholder="Search name, IP, model…" ariaLabel="Search name, IP, model…: Search OLTs by name, IP address, or model" />
        {/* Reset toolbar saat pencarian aktif dan hasil tidak
            kosong, pola Configured dan Unconfigured (putaran
            122): tanpa ini pencarian hanya bisa dilepas dengan
            menghapus teks isian manual, dan Hapus pencarian di
            keadaan kosong tidak terjangkau selagi hasil ada.
            Ikut tampil selagi muat awal berjalan, placeholder
            kosong berjalan, dan galat awal tanpa data (putaran
            580, pola tab Zone/Preset 579): syarat lama hanya
            menampilkannya sesudah baris tiba, jadi di mobile
            isian cari selebar baris 350px di y201 tanpa Clear,
            lalu menyusut mendadak ke 233px saat Clear 105x44px
            muncul x265 y183 begitu 3 baris tiba (terukur q=1
            390px), sedangkan desktop Clear sebaris x516 y174
            dan tabel tetap y237; galat awal tersaring q=ab
            hanya memegang Try Again (desktop x755 y375, mobile
            x150 y403) tanpa jalan keluar satu klik dari
            pencarian aktif. Hasil kosong yang sudah tiba tetap
            hanya Clear empty state, tanpa duplikasi. */}
        {searching && (allRows.length > 0 || olts.isPending
          || (olts.isPlaceholderData && !olts.isError && allRows.length === 0)
          || (olts.isError && !olts.data)) && (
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
        <NoticeBanner tone="down" className="mb-6">Connection check for {recheck.variables ? oltLabelOf(recheck.variables) : "OLT"} failed: {recheck.error.message}</NoticeBanner>
      )}

      {/* Jejak job cek koneksi di atas tabel (putaran 292):
          hasil jobnya terbaca di halaman pemicunya, bukan hanya
          dari status baris yang berubah diam-diam. */}
      {recheckJobs.length > 0 && (
        <div className="mb-6 [&>*:first-child]:mt-0">
          {recheckJobs.map((s) => <JobTrace key={s.jobId} jobId={s.jobId} />)}
        </div>
      )}

      <TableCard
        caption="OLT List"
        card={(o: OltRow) => (
          <MobileCard key={o.id} onClick={() => navigate(`/olt/${o.id}`)}>
            {/* Kartu sentuhan tidak punya hover: teks terpotong titik-titik
                tidak bisa dipulihkan, jadi nama dan galat membungkus
                dua baris alih-alih truncate satu baris. */}
            {/* Kepala kartu MobileCardHead bersama (putaran 234):
                judul 15px + kapsul status, gap-3 putaran 136. */}
            {/* Nama adalah pembuka asli kartu (putaran 335): kartu klik
                tidak lagi role button karena berisi tombol aksi.
                Bantalan vertikal diimbangi margin negatif pola tautan
                nama tabel desktop halaman ini. */}
            <MobileCardHead title={(
              <Link to={`/olt/${o.id}`} aria-label={`${oltLabelOf(o)}: OLT details`}
                    onClick={(e) => e.stopPropagation()}
                    className={`-my-3 block origin-left py-3 ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.98]`}>{oltNameOf(o)}</Link>
            )}>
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
                /* Owner hanya kolom superadmin di tabel desktop;
                   kartu mobile lama tidak menyebutnya sama sekali
                   sehingga superadmin di ponsel tidak tahu OLT ini
                   milik siapa tanpa membuka detail (putaran 609). */
                ...(isSuper ? [<span key="owner">Owner {orDashSr(o.owner_name, "owner not recorded yet")}</span>] : []),
              ]} />
            </p>
            <p className={cardMetaNext}>
              <MetaSegments segments={!(o.is_active && oltStatusIs(o.status, "online")) ? [
                /* Penyebutnya disebut sr-only (putaran 210): sel
                   desktop halaman ini sudah membawa salinan sr
                   penuhnya, kartu mobile ini hanya "—/N" polos
                   sehingga pembaca layar tidak tahu N itu
                   hitungan apa. */
                <span key="count" className={monoNowrap}>—/{nf.format(o.onu_count)}<span className="sr-only"> {pluralUnit("ONU", o.onu_count)} registered</span></span>,
                <span key="state" className="whitespace-nowrap">status unknown</span>,
                /* Suhu OLT tidak terhubung adalah bacaan beku:
                   dinyatakan belum terbaca seperti strip kolom
                   Temperature desktop, bukan hilang diam-diam
                   dari kartu (putaran 612). */
                <span key="temp" className="whitespace-nowrap">temperature not read yet</span>,
              ] : [
                <span key="count" className="whitespace-nowrap"><span className="font-mono-num">{nf.format(o.onu_online)}/{nf.format(o.onu_count)}</span> online</span>,
                /* LOS merah semibold seperti sel ONU online desktop
                   halaman ini: segmen redup polos lama membuat
                   hitungan serat putus terbaca meta biasa di kartu
                   mobile (putaran 164). */
                ...(o.onu_los > 0 ? [<span key="los" className="font-semibold whitespace-nowrap text-down"><span className="font-mono-num">{nf.format(o.onu_los)}</span> LOS</span>] : []),
                /* Suhu belum terbaca dinyatakan, bukan segmennya
                   dilewatkan: kolom Temperature desktop strip
                   bersalinan sr-only dan kartu Dashboard menulis
                   Temperature strip untuk keadaan yang sama,
                   kartu ini lama terbaca suhu tidak ada (612). */
                o.temperature_c !== null ? <TempValue key="temp" value={o.temperature_c} /> : <span key="temp" className="whitespace-nowrap">temperature not read yet</span>,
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
            {/* Galat spasi-saja bukan galat: tanpa penjaga trim ia menyisakan baris/banner kosong (putaran 621). */}
            {Boolean(o.last_error?.trim()) && <p className={`${cardMetaNext} break-words`}>{o.last_error}</p>}
            <div className={cardActions} onClick={(e) => e.stopPropagation()}>
              <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${oltLabelOf(o)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === o.id} onClick={() => setDrawer({ edit: o })}>Edit</Button>
              {/* Cek koneksi bersama menonaktifkan tombol semua
                  baris: baris bukan sasaran menyebut sebab
                  tunggunya di nama aksesibel (putaran 204) dan
                  title seperti sebab lain di rantai yang sama,
                  bukan hanya aria-label (putaran 384). */}
              <Button size="sm" variant="secondary" className="w-full" blocked={!o.is_active} title={!o.is_active ? "OLT is inactive; enable it first" : recheckUnknownFor(o.id) ? "The previous check status could not be read; retry reading it in the trace below first." : recheckRunningFor(o.id) ? "A connection check is already running for this OLT." : recheck.isPending && recheckTarget !== o.id ? "Waiting for another OLT connection check to finish." : undefined} aria-label={recheckAria(o)} onClick={() => { if (!o.is_active) return; setRecheckTarget(o.id); recheck.mutate(o); }} disabled={recheck.isPending || recheckBusyFor(o)} busy={recheckBusyFor(o)}>{recheckLabel(o)}</Button>
              <Button size="sm" variant="danger" className="col-span-2 w-full" aria-label={`Delete ${oltLabelOf(o)}`} aria-haspopup="dialog" aria-expanded={remove?.id === o.id} onClick={() => openRemove(o)}>Delete</Button>
            </div>
            {/* Sebab Check connection terhalang terlihat, bukan
                hanya title: kartu mobile tidak punya hover,
                jadi arahan mengaktifkan OLT dulu lama tidak
                pernah tampil (putaran 327, pola sebab terlihat
                kartu Unconfigured). */}
            {!o.is_active && <p className={`mt-1.5 ${mutedText}`} role="status">OLT is inactive; enable it first.</p>}
          </MobileCard>
        )}
        query={{ ...olts, data: pageRows, refetch: retryOlts }}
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
           (terukur ulang putaran 546 sesudah lebar kolom
           berubah di putaran 248/252/275/417: superadmin 59px
           pada 1024 sampai 1173, satu baris 43px mulai 1174,
           kembali 59px pada 1280 sampai 1366 saat xl menambah
           kolom Tipe dan Temperature, lalu 43px mulai 1367;
           ambang lama 1130/1330 dari putaran 182 sudah basi
           sehingga skeleton 16px lebih pendek dari kepala asli
           di 1130-1173 dan 1330-1366; admin 59px pada 1024 dan
           43px mulai 1050). Kepala skeleton bawaan satu baris
           43px membuat isi melompat 16px saat data tiba di
           lebar itu, jadi cerminnya mengikuti peran dan lebar
           seperti kepala skeleton Port PON/Uplink. */
        skeletonHeadClass={isSuper ? "h-[59px] min-[1174px]:h-[43px] xl:h-[59px] min-[1367px]:h-[43px]" : "h-[59px] min-[1050px]:h-[43px]"}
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
              <Link to={`/olt/${o.id}`} aria-label={`${oltLabelOf(o)}: OLT details`} className={`-my-2.5 inline-flex min-h-11 items-center py-2.5 text-ink ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.98] lg:min-h-10`} onClick={(e) => e.stopPropagation()}>{oltNameOf(o)}</Link>
            </td>
            <td className={monoRight}>{o.host}</td>
            {/* Vendor di atas, model mono di bawahnya seperti
                identitas berpasangan tabel lain: sebaris lama
                membungkus di spasi vendor-model pada kolom 6% 2xl
                (tangkapan putaran 329 "ZTE / C320") sehingga titik
                bungkusnya bergantung panjang nama vendor; tumpukan
                sengaja membuat ritmenya tetap dan barisnya tidak
                meninggi karena sel tetangga sudah dua baris. Model
                kode mono seperti segmen model kartu mobile halaman
                ini (putaran 148). */}
            <td className="hidden xl:table-cell">
              <span className={blockBreak}>{vendorLabel(o.vendor)}</span>
              <span className={cellSubMono}>{orDashSr(o.model, "model not read yet")}</span>
            </td>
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
              {/* Galat spasi-saja bukan galat: tanpa penjaga trim ia menyisakan baris/banner kosong (putaran 621). */}
              {Boolean(o.last_error?.trim()) && <span className="mx-auto mt-0.5 block max-w-56 text-xs leading-relaxed break-words text-muted">{o.last_error}</span>}
            </td>
            <td className="text-right">
              {!(o.is_active && oltStatusIs(o.status, "online")) ? (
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
                <span className="flex flex-wrap items-center justify-end gap-x-2 gap-y-1 font-mono-num"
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
            {/* Temperature OLT yang tidak terhubung adalah bacaan
                beku terakhir, bukan keadaan kini: strip belum
                diketahui seperti Dashboard dan kartu mobile
                halaman ini (putaran 314). */}
            <td className="hidden text-right xl:table-cell"><TempValue value={o.is_active && oltStatusIs(o.status, "online") ? o.temperature_c : null} /></td>
            {/* Waktu berpasangan seperti tabel Log (putaran 95):
                relatif terlihat di bawah absolutnya. */}
            <td className="text-right">
              <PairedTime iso={o.last_sync_at} />
            </td>
            <td className="text-right">
              {/* Tanpa tautan "Detail OLT" terpisah: nama OLT dan klik
                  baris sudah membuka detail yang sama. */}
              {/* Baris aksi OLT boleh membungkus di bawah 2xl
                  (bukan rowActions nowrap): tiga tombolnya
                  (Edit, Check connection, Delete) butuh ±261px
                  isi, lebih lebar dari kolom Actions di xl,
                  sehingga flex nowrap justify-end lama mendorong
                  tombol Edit meluber ke kiri menimpa jam Last
                  Sync (tangkapan sesudah putaran 248).
                  Membungkus menurunkan tombol ke baris kedua
                  rata kanan alih-alih menimpa sel tetangga.
                  Mulai 2xl Actions 22% (±270px isi) menampung
                  ketiganya dan barisnya nowrap (putaran 275,
                  sesudah 20% terbukti masih membungkus di
                  1600px); celah antar tombol 4px rata (gap-x-1),
                  celah 2px khusus 2xl lama membuat target
                  bersebelahan paling rapat di halaman ini
                  (putaran 300). */}
              <div className="flex flex-wrap items-center justify-end gap-x-1 gap-y-2 2xl:flex-nowrap" onClick={(e) => e.stopPropagation()}>
                <Button size="sm" variant="quiet" aria-label={`Edit ${oltLabelOf(o)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === o.id} onClick={() => setDrawer({ edit: o })}>Edit</Button>
                <Button size="sm" variant="quiet" blocked={!o.is_active} title={!o.is_active ? "OLT is inactive; enable it first" : recheckUnknownFor(o.id) ? "The previous check status could not be read; retry reading it in the trace below first." : recheckRunningFor(o.id) ? "A connection check is already running for this OLT." : recheck.isPending && recheckTarget !== o.id ? "Waiting for another OLT connection check to finish." : undefined} aria-label={recheckAria(o)} onClick={() => { if (!o.is_active) return; setRecheckTarget(o.id); recheck.mutate(o); }} disabled={recheck.isPending || recheckBusyFor(o)} busy={recheckBusyFor(o)}>
                  {recheckLabel(o)}
                </Button>
                <Button size="sm" variant="dangerQuiet" aria-label={`Delete ${oltLabelOf(o)}`} aria-haspopup="dialog" aria-expanded={remove?.id === o.id} onClick={() => openRemove(o)}>Delete</Button>
              </div>
              {/* Sebab terhalang terlihat di bawah aksi seperti
                  kartu mobile halaman ini, bukan hanya title
                  hover (putaran 327). */}
              {!o.is_active && <span className={`mt-1.5 block break-words text-right ${mutedText}`} role="status">OLT is inactive; enable it first.</span>}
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
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={allRows.length} unit="OLT"
                    /* Cakupan total mengikuti kuerinya (putaran 320):
                       selagi mencari, serverTotal adalah hitungan
                       yang cocok dengan pencarian, bukan seluruh OLT
                       terdaftar seperti kata nota lama. */
                    totalNote={olts.data?.truncated ? `loaded of ${nf.format(serverTotal)} ${searching ? "matching the search" : "registered"}; narrow the search to reach the rest.` : undefined}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="OLT list pagination" />}
        </PageFooter>
      )}

      {drawer && <OltDrawer edit={drawer.edit} onClose={() => setDrawer(null)} />}
      {remove && removeShown && <DeleteDialog olt={removeShown} label={oltLabelOf(removeShown)} gone={removeGone} onClose={() => setRemove(null)} />}
    </>
  );
}
