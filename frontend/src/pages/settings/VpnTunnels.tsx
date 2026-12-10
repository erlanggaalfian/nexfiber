/** Settings -> VPN Tunnels: OpenVPN untuk MikroTik lokasi pelanggan.
 *  Status disinkronkan server tiap menit dari status log OpenVPN;
 *  halaman ini juga menyinkronkan saat dibuka.
 */
import {
  ArrowsClockwise, Check, Copy, DownloadSimple, Plus, ShieldCheck,
} from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { Confirm, Drawer, Field, InlineSettingCard, MetaSegments, MobileCard, MobileCardHead, TableCard, cardActions, cardMetaFirst, cardMetaNext, dashSr, rowActions, textareaInput, monoInput, kpiGrid4, monoNowrap, chipWrapRow, mutedText } from "../../components/crud";
import { BytesText, NoticeBanner, PageTitle, PairedTime, StaleBanner, fmtAgo, fmtDateTime, hostTokenValid, ipv4Valid, nf, pluralUnit } from "../../components/data";
import { ModalShell, PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { SectionHeader } from "../../components/ui/SectionHeader";
import { StatCard } from "../../components/ui/StatCard";
import { TonePill } from "../../components/ui/StatusBadge";
import { api, download, getToken, type VpnList, type VpnTunnel } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { copyText } from "../../lib/clipboard";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const schema = z.object({
  username: z.string().min(1, "Required").max(64, "At most 64 characters")
    .refine((v) => /^[A-Za-z0-9_-]+$/.test(v.trim()),
      "Only letters, numbers, hyphens, and underscores"),
  /* Karakter kontrol ditolak backend di pintu masuk
     (tidak punya bentuk aman di skrip .rsc dan
     chap-secrets): nyatakan di isian, bukan galat umum
     sesudah kirim (putaran 267). */
  /* Service backend menolak semua whitespace, bukan hanya
     kontrol: spasi di tengah kata sandi lama lolos skema
     ini lalu menjadi 422 umum (putaran 273). */
  password: z.string().max(128, "At most 128 characters")
    .refine((v) => !/\s/.test(v), "Password must not contain spaces")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v), "Password must not contain control characters"),
  routes: z.string().max(2000, "Too long"),
});
type Form = z.input<typeof schema>;

/* Ukuran byte memakai formatBytes bersama di components/data.
   Arah traffic dari sudut server OpenVPN: bytes_in diterima server
   dari MikroTik, bytes_out dikirim server ke MikroTik, jadi labelnya
   masuk/keluar, bukan panah download/upload yang sudutnya ambigu.
   Tiap arah satu segmen nowrap: bungkus baris hanya boleh jatuh di
   antara segmen, satuan tidak pernah yatim di baris sendiri
   (tangkapan putaran 51: "keluar 45,4 / MB" di sel TRAFIK). */
/* Tiap CIDR satu chip mono nowrap: bungkus baris hanya boleh
   jatuh di antara chip, tidak pernah di tengah angka (bentuk
   teks lepas break-words lama mematahkan 192.168.190.0/23
   menjadi dua baris yang terbaca seperti dua nilai, tangkapan
   putaran 84). Chip 12px (CIDR 15 karakter ±108px + bantalan
   12px) berpasangan dua per baris di kolom Routes xl/2xl yang
   dilebarkan di bawah, sehingga empat rute mikrotik-1 tampil
   dua baris setinggi PairedTime dan Traffic di sebelahnya,
   bukan empat baris teks koma 14px yang menjulang sendiri
   (tangkapan sebelum 253). Rute terpanjang 18 karakter tetap
   utuh satu chip dan membungkus jujur ke baris berikutnya. */
function RoutesText({ routes }: { routes: string[] }) {
  return (
    <span className={chipWrapRow}>
      {routes.map((r) => (
        <span key={r} className="rounded-sm bg-sunken px-1.5 py-0.5 font-mono-num text-xs whitespace-nowrap">{r}</span>
      ))}
    </span>
  );
}

function TrafficText({ t, stacked = false }: { t: VpnTunnel; stacked?: boolean }) {
  return (
    /* Sel desktop sempit: sebaris berpemisah membuka baris kedua
       dengan pemisah yatim (tangkapan putaran 95), jadi desktop
       bertumpuk dua baris seperti waktu berpasangan; kartu mobile
       cukup lebar untuk sebaris. */
    <MetaSegments stacked={stacked} segments={[
      /* Byte persis ikut terbaca pembaca layar dan tampil di title
         untuk hover desktop: formatBytes membulatkan ke satu
         desimal (probe putaran 93: nilai persis hanya di span
         sr-only, tidak terjangkau mata). */
      /* Kata masuk/keluar sans, nilai BytesText mono/sans: bungkus
         mono utuh lama memono-kan kata dan satuan (putaran 163). */
      <span key="in" className="whitespace-nowrap" title={t.bytes_in !== null ? `${nf.format(t.bytes_in)} ${pluralUnit("byte", t.bytes_in)}` : undefined}>in <BytesText value={t.bytes_in} />{t.bytes_in !== null && <span className="sr-only"> ({nf.format(t.bytes_in)} {pluralUnit("byte", t.bytes_in)})</span>}</span>,
      <span key="out" className="whitespace-nowrap" title={t.bytes_out !== null ? `${nf.format(t.bytes_out)} ${pluralUnit("byte", t.bytes_out)}` : undefined}>out <BytesText value={t.bytes_out} />{t.bytes_out !== null && <span className="sr-only"> ({nf.format(t.bytes_out)} {pluralUnit("byte", t.bytes_out)})</span>}</span>,
    ]} />
  );
}

function TunnelDrawer({ edit, onClose }: { edit: VpnTunnel | null; onClose: () => void }) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, watch, setValue, setError, setFocus, clearErrors } = useForm<Form>({
    resolver: zodResolver(schema),
    mode: "onTouched",
    defaultValues: {
      username: edit?.username ?? "",
      password: "",
      routes: edit ? edit.routes.join("\n") : "",
    },
  });
  const save = useMutation({
    mutationFn: (f: Form) => {
      const v = schema.parse(f);
      const routes = v.routes.split("\n").map((r) => r.trim()).filter(Boolean);
      if (edit) {
        return api<VpnTunnel>(`/api/settings/vpn-tunnels/${edit.id}`, {
          method: "PATCH",
          json: { routes, ...(v.password ? { password: v.password } : {}) },
        });
      }
      return api<VpnTunnel>("/api/settings/vpn-tunnels", {
        method: "POST",
        json: { username: v.username.trim(), password: v.password, routes },
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["vpn-tunnels"] });
      onClose();
    },
  });
  /* Galat simpan server dan galat manual password/rute tidak
     menetap selagi isian dikoreksi: galat lama di kaki drawer
     terbaca sebagai penilaian atas nilai yang baru diketik
     (pola drawer profil TR-069 putaran 125). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch((_v, { name }) => {
      if (name === "password" || name === "routes" || name === "username") clearErrors(name);
      if (saveRef.current.isError) saveRef.current.reset();
    });
    return () => sub.unsubscribe();
  }, [watch, clearErrors]);

  return (
    <Drawer
      title={edit ? `Edit ${edit.username}` : "Add VPN tunnel"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit((f) => {
        // Username duplikat (huruf kecil) ditabrak indeks unik
        // fungsional backend menjadi 409 sesudah kirim; tahan
        // di isiannya dari daftar tunnel yang sudah termuat
        // (putaran 269, pola duplikat putaran 268).
        if (!edit) {
          const listNow = qc.getQueryData<VpnList>(["vpn-tunnels"]);
          if (listNow?.tunnels.some((t) => t.username.toLowerCase() === f.username.trim().toLowerCase())) {
            setError("username", { message: "A VPN tunnel with this username already exists" });
            setFocus("username");
            return;
          }
        }
        // Password baru dan rute CIDR divalidasi sebagai galat
        // isian dengan fokus ke isiannya, bukan pesan umum sesudah
        // permintaan terkirim.
        if ((edit ? f.password.length > 0 : true) && f.password.length < 6) {
          setError("password", { message: "Password must be at least 6 characters" });
          document.getElementById("vpn-password")?.focus();
          return;
        }
        /* Validasi rute meniru aturan backend (normalize_ipv4_network
           strict + batas 32 rute): host bits terisi, /0, jaringan
           loopback/multicast/reserved, dan garis miring ganda lama
           lolos cek longgar di sini lalu ditolak 422 umum sesudah
           terkirim (putaran 265). */
        const routeLines = f.routes.split("\n").map((r) => r.trim()).filter(Boolean);
        const badRoute = routeLines.find((r) => {
          const parts = r.split("/");
          if (parts.length !== 2) return true;
          const [ip, prefix] = parts;
          if (!ipv4Valid(ip) || !/^\d+$/.test(prefix)) return true;
          const octetTexts = ip.split(".");
          if (octetTexts.some((t) => t.length > 1 && t.startsWith("0"))) return true;
          const octets = octetTexts.map(Number);
          const plen = Number(prefix);
          if (plen < 1 || plen > 32) return true;
          const addr = octets.reduce((a, o) => a * 256 + o, 0);
          const hostBits = 32 - plen;
          if (addr % 2 ** hostBits !== 0) return true;
          const broadcast = addr + 2 ** hostBits - 1;
          const nonUnicast = (n: number) => {
            const first = Math.floor(n / 16777216);
            return n === 0 || first === 127 || first >= 224;
          };
          return nonUnicast(addr) || nonUnicast(broadcast);
        });
        if (routeLines.length > 32) {
          setError("routes", { message: "At most 32 routes per tunnel" });
          setFocus("routes");
          return;
        }
        if (badRoute) {
          setError("routes", { message: `Route "${badRoute}" is not a valid unicast network CIDR, e.g. 10.10.0.0/24` });
          setFocus("routes");
          return;
        }
        /* Baris rute yang sama persis didedupe diam-diam
           backend (sorted(set(...)) sesudah kanonisasi):
           simpan "sukses" dengan rute lebih sedikit dari
           yang diketik operator. Nyatakan sebagai galat
           isian; tumpang tindih antar-rute milik sendiri
           tetap diterima backend dan tidak ditahan di sini
           (putaran 269). */
        const seenRoutes = new Set<string>();
        const dupRoute = routeLines.find((r) => {
          const [ip, prefix] = r.split("/");
          const key = `${ip.split(".").reduce((a, o) => a * 256 + Number(o), 0)}/${Number(prefix)}`;
          if (seenRoutes.has(key)) return true;
          seenRoutes.add(key);
          return false;
        });
        if (dupRoute) {
          setError("routes", { message: `Route "${dupRoute}" is listed twice` });
          setFocus("routes");
          return;
        }
        /* Tabrakan route dengan tunnel lain atau subnet VPN
           ditolak backend sebagai konflik umum: nilai dari
           daftar tunnel yang sudah termuat di halaman ini
           (query yang sama, tanpa permintaan baru) supaya
           sebabnya menempel di isian routes (putaran 267).
           Daftar belum termuat berarti cek dilewati dan
           backend tetap penegak terakhir. */
        const listData = qc.getQueryData<VpnList>(["vpn-tunnels"]);
        if (listData) {
          const toRange = (cidr: string) => {
            const [ip, prefix] = cidr.split("/");
            const start = ip.split(".").reduce((a, o) => a * 256 + Number(o), 0);
            return { start, end: start + 2 ** (32 - Number(prefix)) - 1 };
          };
          const mine = routeLines.map(toRange);
          const overlaps = (a: { start: number; end: number }, b: { start: number; end: number }) =>
            a.start <= b.end && b.start <= a.end;
          const subnetRange = listData.subnet.includes("/") ? toRange(listData.subnet) : null;
          const hitSubnet = subnetRange && routeLines.find((_r, i) => overlaps(mine[i], subnetRange));
          if (hitSubnet) {
            setError("routes", { message: `Route "${hitSubnet}" overlaps the VPN subnet ${listData.subnet}` });
            setFocus("routes");
            return;
          }
          const hitOther = listData.tunnels
            .filter((t) => t.id !== edit?.id)
            .flatMap((t) => t.routes.map((r) => ({ tunnel: t.username, route: r, range: toRange(r) })))
            .find((o) => mine.some((m) => overlaps(m, o.range)));
          if (hitOther) {
            setError("routes", { message: `Route overlaps route ${hitOther.route} of tunnel ${hitOther.tunnel}` });
            setFocus("routes");
            return;
          }
        }
        save.mutate(f);
      })}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Username (certificate CN)" required error={formState.errors.username?.message}
             hint={edit ? "The username is the certificate CN and cannot be changed; create a new tunnel if another name is needed." : undefined}>
        <input
          className={monoInput}
          autoFocus={shouldAutoFocus()}
          autoComplete="off"
          spellCheck={false}
          placeholder="Example: mikrotik-3"
          disabled={!!edit}
          {...register("username")}
        />
      </Field>
      {/* PasswordInput bersama (tombol mata) seperti drawer settings
          lain; shouldDirty wajib supaya Simpan dan guard buang
          perubahan menyala saat password baru diketik. */}
      <Field label={edit ? "New password (leave blank to keep)" : "Password"} required={!edit} error={formState.errors.password?.message}
             hint="At least 6 characters, without spaces.">
        <PasswordInput id="vpn-password" label="Password" value={watch("password") ?? ""}
                       onChange={(v) => setValue("password", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      <Field label="Routes (one CIDR per line)" error={formState.errors.routes?.message}>
        {/* Token textarea bersama: token input ber-tinggi tetap
            membuat rows mati dan kotak CIDR setinggi satu baris
            (putaran 125); mono seperti kolom Rute tabelnya. */}
        <textarea
          className={`${textareaInput} font-mono-num`}
          autoComplete="off" spellCheck={false}
          rows={4}
          placeholder={"Example: 10.10.0.0/24\n192.168.10.0/24"}
          {...register("routes")}
        />
      </Field>
    </Drawer>
  );
}

function ScriptModal({ tunnel, onClose }: { tunnel: VpnTunnel; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const script = useQuery({
    queryKey: ["vpn-script", tunnel.id],
    queryFn: async () => {
      const res = await fetch(`/api/settings/vpn-tunnels/${tunnel.id}/mikrotik-script`, {
        headers: { Authorization: `Bearer ${getToken() ?? ""}` },
      });
      if (!res.ok) throw new Error(`Failed to load the script (HTTP ${res.status})`);
      return res.text();
    },
  });
  const dl = useMutation({
    mutationFn: () => download(
      `/api/settings/vpn-tunnels/${tunnel.id}/mikrotik-script`,
      `setup-VPN-Nexfiber-${tunnel.username}.rsc`),
    /* Download berhasil membersihkan galat salin lama: banner kaki
       menyarankan download sebagai jalan keluar, jadi sesudah jalan
       itu berhasil pesannya tidak boleh menetap (putaran 163). */
    onSuccess: () => setCopyFailed(false),
  });
  // Baca-saja: tanpa onSubmit kaki hanya "Tutup" di kanan, aksi
  // Salin/Download di extra kaki yang selalu terlihat (pola galat dan
  // aksi kaki putaran 124): di badan modal keduanya bisa jatuh di
  // bawah lipatan sheet mobile sesudah pre panjang (putaran 125).
  // "Salin skrip" satu-satunya tombol utama (Drawer lama memberi
  // tombol Simpan yang sebenarnya menutup).
  const scriptError = copyFailed
    ? (script.data ? "Failed to copy the script. Download the .rsc file or copy the text manually." : "The script has not loaded yet, there is nothing to copy.")
    : dl.error?.message ?? null;
  return (
    <ModalShell title={`MikroTik script for ${tunnel.username}`} onClose={onClose} closeLabel="Close"
                error={scriptError}
                extra={(
                  <span className="flex flex-wrap gap-x-2 gap-y-3">
                    <Button
                      variant="primary"
                      blocked={!script.data}
                      aria-label={!script.data ? "Copy script: script not loaded yet" : undefined}
                      onClick={() => {
                        if (!script.data) { setCopyFailed(true); return; }
                        /* Salin lewat copyText bersama: kegagalan clipboard
                           (izin browser) dinyatakan, bukan diam-diam, dan
                           penanda Tersalin kembali sesudah dua detik. */
                        void copyText(script.data).then((ok) => {
                          setCopied(ok);
                          setCopyFailed(!ok);
                          // Galat download lama tidak menetap di samping
                          // penanda Tersalin: dua pesan berlawanan
                          // untuk aksi yang baru saja berhasil
                          // (putaran 129).
                          if (ok) dl.reset();
                          if (ok) window.setTimeout(() => setCopied(false), 2000);
                        });
                      }}
                    >
                      {copied ? <Check size={14} /> : <Copy size={14} />} {copied ? "Copied" : "Copy script"}
                    </Button>
                    <span className="sr-only" role="status">{copied ? "Script copied" : ""}</span>
                    <Button busy={dl.isPending} blocked={!script.data}
                            aria-label={!script.data ? "Download .rsc: script not loaded yet" : undefined}
                            onClick={() => { if (!script.data) { setCopyFailed(true); return; } dl.mutate(); }}>
                      <DownloadSimple size={14} /> Download .rsc
                    </Button>
                  </span>
                )}>
      {/* mb-4 setoken catatan dialog lain (password sementara
          Users, catatan dialog Logs): mb-3 lama menempelkan
          blok skrip 4px lebih rapat ke paragraf pembukanya
          dari ritme antar-blok 16px badan dialog (putaran 223). */}
      <p className={`mb-4 ${mutedText}`}>
        Run this script on the MikroTik (System, Scripts, or paste it in the terminal).
        The script downloads the certificate, imports it, then creates the OpenVPN client.
      </p>
      {script.isPending ? (
        /* Blok skeleton setinggi area skrip: teks "Memuat skrip…"
           polos lama membuat modal melompat saat pre tiba
           (putaran 125). */
        <div aria-busy>
          <span className="sr-only" role="status">Loading script…</span>
          <div aria-hidden className="flex min-h-64 flex-col gap-2 rounded-md bg-sunken p-3.5">
            {Array.from({ length: 8 }, (_, i) => (
              <div key={i} className={`h-3 rounded-sm bg-line ${i % 3 === 2 ? "w-1/2" : "w-full"}`} />
            ))}
          </div>
        </div>
      ) : script.isError && !script.data ? (
        /* Galat muat menggantikan seluruh isi modal, jadi ia
           banner keluarga halaman seperti galat muat drawer
           port uplink (putaran 115), bukan teks merah polos:
           teks polos terbaca catatan kaki padahal skripnya
           tidak termuat sama sekali. Tombol di banner
           berwarna secondary (aturan putaran 112); quiet
           cobalt tenggelam di latar banner. */
        <NoticeBanner tone="down" flex>
          {script.error.message}
          <Button size="sm" variant="secondary" className="ml-auto" aria-label="Try loading the script again" onClick={() => script.refetch()} busy={script.isFetching}>Try Again</Button>
        </NoticeBanner>
      ) : (
        <>
          {/* Refresh gagal dengan skrip lama di cache tidak
              menghapus skripnya: Salin dan Download tetap bekerja
              atas teks yang tampil, kebasiannya dinyatakan
              banner basi (putaran 129). */}
          {script.isError && <StaleBanner className="mb-4" onRetry={() => script.refetch()} busy={script.isFetching} />}
          {/* Radius-md dan bantalan p-3.5 setoken blok pre Log dan
             JobTrace: p-3 lama menempelkan teks skrip 2px lebih
             rapat ke tepi daripada blok kode lain (putaran 153).
             tabIndex supaya isi pre yang bergulir terjangkau
             keyboard seperti pre JobTrace (putaran 125). */}
          {/* font-mono-num setoken blok pre log TR-069 dan
              terminal CLI: font-mono polos membuat digit skrip
              (IP, port) tidak tabular seperti blok kode lain
              (putaran 161). */}
          {/* overscroll-x-contain setoken blok mentah dialog Logs
              dan jejak CLI JobTrace: geser mendatar yang mentok
              tidak merambat, badan modal tetap tertahan aturan
              sentral CSS .overflow-y-auto (contain penuh menahan
              gulir tegak, keluhan pemilik 2026-12-09). */}
          <pre tabIndex={0} aria-label="MikroTik script contents" className="max-h-96 overflow-auto overscroll-x-contain rounded-md bg-sunken p-3.5 font-mono-num text-xs whitespace-pre-wrap break-words">
            {script.data}
          </pre>
        </>
      )}
    </ModalShell>
  );
}

export function VpnTunnels() {
  const { me } = useAuth();
  // Tunnel dan host adalah baris global yang menerapkan route di
  // server: tulis hanya Superadmin (backend menolak Admin 403,
  // putaran 25). Skrip tetap bisa dilihat manager.
  const canWrite = me.role === "superadmin";
  const qc = useQueryClient();
  const [drawer, setDrawer] = useState<{ edit: VpnTunnel | null } | null>(null);
  const [del, setDel] = useState<VpnTunnel | null>(null);
  const [scriptFor, setScriptFor] = useState<VpnTunnel | null>(null);
  const [host, setHost] = useState<string | null>(null);

  const list = useQuery({
    queryKey: ["vpn-tunnels"],
    queryFn: () => api<VpnList>("/api/settings/vpn-tunnels"),
    refetchInterval: 30_000,
  });
  const [syncNote, setSyncNote] = useState(false);
  const sync = useMutation({
    mutationFn: () => api("/api/settings/vpn-tunnels/sync", { method: "POST" }),
    onMutate: () => setSyncNote(false),
    // Sukses tidak lagi diam dan tidak jauh: banner status di slot
    // yang sama dengan banner galatnya, tepat di bawah pemicu di
    // judul halaman; toast pojok bawah lama terpisah dari pemicu
    // sementara gagalnya menempel di dekat pemicu (putaran 125).
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["vpn-tunnels"] });
      setSyncNote(true);
    },
  });
  // Nota sukses sinkron kedaluwarsa sendiri: daftar menyegar tiap
  // 30 detik, jadi banner "disinkronkan" yang menetap selamanya
  // terbaca sebagai keadaan kini padahal sinkron manualnya sudah
  // lama (putaran 129).
  useEffect(() => {
    if (!syncNote) return;
    const id = window.setTimeout(() => setSyncNote(false), 8000);
    return () => window.clearTimeout(id);
  }, [syncNote]);
  const delMut = useMutation({
    mutationFn: (id: number) => api(`/api/settings/vpn-tunnels/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["vpn-tunnels"] });
      setDel(null);
      requestAnimationFrame(() => document.querySelector<HTMLElement>("[data-add-tunnel]")?.focus());
    },
  });
  const saveHost = useMutation({
    mutationFn: (server_host: string) => api<VpnList>("/api/settings/vpn-tunnels/settings", {
      method: "PUT", json: { server_host },
    }),
    onSuccess: (data) => {
      qc.setQueryData(["vpn-tunnels"], data);
      setHost(null);
    },
  });

  const d = list.data;
  /* Penyegaran berkala gagal dengan data lama: banner basi
     setingkat halaman di bawah ini menandai kartu KPI, kartu
     host, dan tabel sekaligus, jadi banner basi bawaan
     TableCard dimatikan (isError hanya tanpa data) supaya
     keadaan yang sama tidak diumumkan dua kali. */
  const tableQuery = {
    isPending: list.isPending,
    isError: list.isError && !d,
    isFetching: list.isFetching,
    error: list.error,
    data: d?.tunnels,
    dataUpdatedAt: list.dataUpdatedAt,
    refetch: list.refetch,
  };

  return (
    <div>
      <PageTitle title="VPN Tunnels" icon={<ShieldCheck size={16} aria-hidden />}
                 meta={d ? (
                   /* Bertumpuk di bawah sm: subjudul mobile membuka
                      baris kedua dengan pemisah yatim (putaran 95). */
                   <MetaSegments stackBelowSm segments={[
                     <span key="h" className="whitespace-nowrap">OpenVPN {d.server_host ? <span className="font-mono-num">{d.server_host}:{d.port}</span> : <>host not set yet <span className="font-mono-num">:{d.port}</span></>}</span>,
                     <span key="s" className="whitespace-nowrap">subnet <span className="font-mono-num">{d.subnet}</span></span>,
                   ]} />
                 ) : "OpenVPN"}>
        {canWrite && (
          <>
            <Button busy={sync.isPending} onClick={() => sync.mutate()}>
              <ArrowsClockwise size={14} /> Sync status
            </Button>
            {/* Daftar kosong: Tambah tunnel di keadaan kosong tabel
                adalah satu-satunya tombol utama (pola
                SpeedProfile, putaran 125). */}
            {!(list.isSuccess && (d?.tunnels.length ?? 0) === 0) && (
              <Button variant="primary" data-add-tunnel onClick={() => setDrawer({ edit: null })}>
                <Plus size={14} /> Add tunnel
              </Button>
            )}
          </>
        )}
      </PageTitle>

      {/* Kedua banner memakai keluarga banner nota bersama
          (mb-6, semibold, sm:px-5): bentuk lama mb-4 dan banner
          galat tanpa semibold membuat dua pemberitahuan setingkat
          bagian di halaman ini berjarak dan berbobot beda dari
          banner halaman lain (putaran 111, item warisan putaran
          110). */}
      {sync.isError && (
        <NoticeBanner tone="down" className="mb-6">
          Failed to sync status: {sync.error.message}
        </NoticeBanner>
      )}
      {syncNote && !sync.isError && (
        <NoticeBanner tone="neutral" role="status" className="mb-6">
          Tunnel status synced.
        </NoticeBanner>
      )}
      {d && !d.status_log_readable && (
        /* gap-y-2 setoken StaleBanner di bawahnya: satu keluarga
           banner membungkus tidak boleh berjarak baris beda
           (putaran 179). */
        <NoticeBanner tone="warn" role="status" flex className="mb-6">
          The OpenVPN status log cannot be read. The tunnel statuses below are the last known state, not a fresh reading.
        </NoticeBanner>
      )}
      {/* Penyegaran 30 detik gagal tidak menghapus angka lama
          diam-diam: kartu KPI dan host di bawah ini memakai
          data terakhir, jadi kebasiannya dinyatakan di sini
          (pola banner basi status ACS TR-069). */}
      {list.isError && d && (
        <StaleBanner className="mb-6" onRetry={() => list.refetch()} busy={list.isFetching} />
      )}

      {/* gap-y lebih lega di mobile: StatCard pipih tanpa bantalan
          (putaran 57), jadi jarak antar baris KPI datang dari grid. */}
      <div className={kpiGrid4}>
        {/* Konteks satu bahasa dengan kartu TR-069: label dan angka
            saja menyisakan dasar kartu kosong dan makna angkanya
            harus ditebak dari labelnya (putaran 133). */}
        <StatCard label="Total tunnels" value={d ? nf.format(d.total) : "—"} emptyReason="count not read yet" loading={list.isPending} context="registered tunnels" />
        <StatCard label="Connected" value={d ? nf.format(d.connected) : "—"} emptyReason="count not read yet" loading={list.isPending} context="active OpenVPN sessions" />
        {/* Nada perhatian hanya saat ada tunnel terputus, pola KPI
            LOS Detail OLT: angka nol tetap netral, tunnel terputus
            bisa disengaja jadi warnanya peringatan, bukan merah. */}
        <StatCard label="Disconnected" value={d ? nf.format(d.disconnected) : "—"} emptyReason="count not read yet" tone={d && d.disconnected > 0 ? "warn" : undefined} loading={list.isPending} context="without an active session" />
        {/* Subnet panjang: ukuran kecil supaya tidak terpotong di ubin mobile. */}
        <StatCard label="Subnet" value={d?.subnet ?? "—"} emptyReason="subnet not read yet" smallValue loading={list.isPending} context="tunnel IP range" />
      </div>

      <InlineSettingCard
        title="OpenVPN public host"
        label="Host the MikroTik connects to"
        value={host ?? d?.server_host ?? ""}
        onChange={(v) => { setHost(v); if (saveHost.isError) saveHost.reset(); }}
        saved={saveHost.isSuccess && host === null}
        placeholder="Example: vpn.example.com"
        disabled={!canWrite || !d}
        canWrite={canWrite}
        saveDisabled={!d || host === null || host.trim() === "" || host === d?.server_host
          || !hostTokenValid(host ?? "", false) || (host ?? "").trim().length > 255}
        saveReason={!d ? "VPN data has not been read yet, so the host cannot be saved yet."
          : host !== null && host.trim() === "" ? "Host must not be empty."
          : host !== null && host !== d?.server_host && !hostTokenValid(host, false) ? "Host must be a valid hostname or unicast IPv4 address, not a loopback address."
          : host !== null && host.trim().length > 255 ? "Host must be at most 255 characters."
          : "No changes to save yet."}
        busy={saveHost.isPending}
        onSave={() => host && saveHost.mutate(host.trim())}
        error={saveHost.error?.message ?? null}
        note={!canWrite ? <p className={`mt-2 ${mutedText}`}>Global VPN tunnels and hosts can only be changed by a Superadmin.</p> : undefined}
      />

      {/* Judul bagian terlihat seperti tiga tabel TR-069: tabel
          ini satu-satunya di Settings yang langsung mengikuti
          kartu pengaturan tanpa kepala bagian (putaran 125). */}
      <SectionHeader title="VPN tunnel list" className="mb-4" />
      <TableCard
        caption="VPN tunnel list"
        query={tableQuery}
        /* Chip rute dua baris (42px) dan tombol Skrip sm yang
           selalu tampil membuat pitch baris 69px (42 + bantalan
           td 26 + garis 1px) untuk semua peran (putaran 253;
           PairedTime dua baris 38px di bawahnya). */
        skeletonRowClass="h-[68px]"
        /* Kartu mobile peran tulis membawa tiga tombol dua
           baris (272px: bantalan 42 + judul 22 + meta 28 +
           meta bertumpuk 68 dengan chip rute dua baris 42px
           putaran 253 + aksi 112 sesudah blok aksi mt-4
           putaran 170); peran baca satu
           tombol Skrip penuh (220px) (putaran 119, 151). */
        cardSkeletonHeight={canWrite ? 272 : 220}
        /* Kolom Terakhir terlihat menyusul kartu mobile yang sudah
           menampilkannya: untuk tunnel terputus, kapan terakhir
           tersambung adalah data penelusuran utama dan sebelumnya
           hanya terbaca dari ponsel. Lebar per breakpoint
           dijumlahkan 100 persen di tiap breakpoint: Aksi 12
           persen lama hanya menyisakan 85px isi di lg untuk tiga
           tombol sebaris ±180px, IP mono 13 karakter meluber dari
           12 persen, dan pill Status berdesakan di 11 persen
           (putaran 125). Traffic disembunyikan di lg (pola kolom
           Vendor OLT Management) supaya tujuh kolom sisanya muat
           tanpa meluber; datanya tetap di kartu mobile dan
           tabel xl ke atas. Segmen CIDR nowrap utuh sebaris. */
        /* Lebar dihitung ulang dari isi mono terpanjang (putaran
           163): CIDR nowrap 16 karakter 128px dan tanggal absolut
           PairedTime 136px meluber dari lebar lama di lg, absolut
           patah dua baris membuat pitch nyata 83px melawan
           skeleton 67px. IP tunnel disembunyikan di bawah xl pola
           Traffic (datanya tetap di kartu mobile) supaya kolom
           Terakhir dan Rute muat sebaris di lg. */
        /* Routes dilebarkan untuk chip dua per baris (putaran
           253): pasangan chip terpanjang mikrotik-1 butuh
           ±230px isi (120 + 106 + celah 6), jadi Routes 22%
           di xl (±232px isi pada tabel ±1184px) dan 19% di
           2xl (±230px isi pada tabel ±1356px); empat rute
           tampil dua baris, bukan empat. Di xl ruangnya dari
           Tunnel IP yang disembunyikan sampai 2xl (datanya
           tetap di kartu mobile dan 2xl, pola Traffic di lg)
           dan Last seen naik 15% sehingga tanggalnya kembali
           satu baris di xl; di 2xl ruangnya dari Traffic
           14% menjadi 10% (segmen bertumpuknya ±75px) dan
           Username 11% menjadi 9% ("mikrotik-1" ±84px).
           Jumlah tetap 100% di tiap breakpoint. */
        columns={[
          { label: "Status", className: "w-[12%] text-center xl:w-[10%]" },
          { label: "Username", className: "w-[12%] xl:w-[9%] 2xl:w-[9%]" },
          { label: "Client IP", className: "w-[16%] xl:w-[14%] 2xl:w-[12%]" },
          { label: "Tunnel IP", className: "hidden 2xl:table-cell 2xl:w-[11%]" },
          { label: "Last seen", className: "w-[18%] text-right xl:w-[15%] 2xl:w-[13%]" },
          { label: "Routes", className: "w-[18%] xl:w-[22%] 2xl:w-[19%]" },
          { label: "Traffic", className: "hidden w-[12%] xl:table-cell xl:w-[11%] 2xl:w-[10%]" },
          /* Aksi xl 19% sejak putaran 249: Script+Edit+Delete
             butuh ±214px termasuk bantalan sel, 17% lama hanya
             201px pada tabel xl ±1184px sehingga Script meluber
             ke Traffic; ruangnya dari Last seen (tanggalnya
             membungkus sesudah koma) dan Traffic bertumpuk. */
          { label: "Actions", className: "w-[24%] text-right xl:w-[19%] 2xl:w-[16%]" },
        ]}
        empty="No VPN tunnels yet."
        /* Ikon kosong ikon judul halaman seperti tabel Settings
           lain: tabel ini satu-satunya di VPN tanpa ikon kosong
           (putaran 147). */
        emptyIcon={<ShieldCheck size={22} aria-hidden />}
        emptyAction={canWrite ? <Button variant="primary" data-add-tunnel onClick={() => setDrawer({ edit: null })}><Plus size={14} /> Add tunnel</Button> : undefined}
        loadingText="Loading VPN tunnels"
        row={(t: VpnTunnel) => (
          <tr key={t.id}>
            {/* Terputus warn, bukan down: tunnel terputus bisa
                disengaja, alasan yang sama dengan KPI Terputus. */}
            <td className="text-center"><TonePill tone={t.status === "connected" ? "up" : "warn"}>{t.status === "connected" ? "Connected" : "Disconnected"}</TonePill></td>
            <td className="font-mono-num font-medium break-words">{t.username}</td>
            {/* IP kosong bersalinan sr-only (putaran 211): tunnel
                terputus belum punya IP klien, strip polos tidak
                terumumkan pembaca layar. */}
            <td className="font-mono-num">{t.client_ip ?? dashSr("no client IP")}</td>
            <td className="hidden font-mono-num 2xl:table-cell">{t.tunnel_ip ?? dashSr("no tunnel IP")}</td>
            {/* Waktu berpasangan seperti tabel Log: absolut mono di
                atas, relatif mono muted terlihat di bawahnya, bukan
                hanya title hover (putaran 95). Baris rute dan traffic
                di sebelahnya sudah dua baris lebih, jadi tinggi
                baris tidak berubah. */}
            <td className="text-right">
              <PairedTime iso={t.last_seen_at} />
            </td>
            {/* Rute kosong berbunyi sama dengan kartu mobile
                "Tanpa rute" untuk pembaca layar (putaran 211). */}
            <td className="font-mono-num">{t.routes.length ? <RoutesText routes={t.routes} /> : dashSr("no routes")}</td>
            <td className="hidden text-sm xl:table-cell"><TrafficText t={t} stacked /></td>
            <td>
              <div className={rowActions}>
                <Button size="sm" variant="quiet" aria-label={`Script ${t.username}`} onClick={() => setScriptFor(t)}>Script</Button>
                {canWrite && (
                  <>
                    <Button size="sm" variant="quiet" aria-label={`Edit ${t.username}`} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                    <Button size="sm" variant="dangerQuiet" aria-label={`Delete ${t.username}`} onClick={() => setDel(t)}>Delete</Button>
                  </>
                )}
              </div>
            </td>
          </tr>
        )}
        card={(t: VpnTunnel) => (
          <MobileCard key={t.id}>
            {/* Kepala kartu MobileCardHead bersama (putaran 235). */}
            <MobileCardHead title={t.username} mono>
              <TonePill tone={t.status === "connected" ? "up" : "warn"}>{t.status === "connected" ? "Connected" : "Disconnected"}</TonePill>
            </MobileCardHead>
            {/* Ritme meta kartu mobile pola putaran 92: judul ke meta
                8px, antar meta 4px, leading-relaxed. */}
            <p className={cardMetaFirst}>
              <MetaSegments segments={[
                <span key="c" className="whitespace-nowrap">client <span className="font-mono-num">{t.client_ip ?? dashSr("no client IP")}</span></span>,
                <span key="t" className="whitespace-nowrap">tunnel <span className="font-mono-num">{t.tunnel_ip ?? dashSr("no tunnel IP")}</span></span>,
              ]} />
            </p>
            {/* Segmen meta utuh seperti kartu SpeedProfile: bungkus
                baris hanya jatuh di antara segmen, pemisah menempel
                pada segmen berikutnya. Bentuk lama menyisakan kata
                "saja" sendirian di baris kedua (tangkapan putaran
                57). Rute memakai RoutesText yang sama dengan tabel
                desktop: tiap CIDR utuh, patah hanya antar CIDR. */}
            <p className={cardMetaNext}>
              {/* Bertumpuk di bawah sm: sebaris berpemisah membuka
                  baris bungkus dengan pemisah yatim (putaran 95). */}
              <MetaSegments stackBelowSm segments={[
                <span key="r" className="min-w-0">{t.routes.length ? <span className="font-mono-num"><RoutesText routes={t.routes} /></span> : "No routes"}</span>,
                <span key="tr"><TrafficText t={t} /></span>,
                /* Waktu persis dan relatifnya sepasang segmen
                   MetaSegments bersarang seperti kartu Logs:
                   relatif di title saja tidak terjangkau sentuhan
                   (putaran 93), dan sebagai segmen luar terpisah
                   ia turun jadi baris yatim sendiri ("baru saja"
                   sebaris, tangkapan putaran 107) karena
                   stackBelowSm menumpuk tiap segmen luar. Pemisah
                   inline lama di dalam satu segmen bisa membuka
                   baris bungkus sebagai yatim; MetaSegments
                   bersarang menempelkan pemisah di akhir segmen
                   tanggalnya (putaran 153). */
                <span key="ls"><MetaSegments segments={[
                  <span key="at" className="whitespace-nowrap">last seen <span className="font-mono-num">{fmtDateTime(t.last_seen_at)}</span></span>,
                  ...(t.last_seen_at ? [<span key="ago" className={monoNowrap}>{fmtAgo(t.last_seen_at)}</span>] : []),
                ]} /></span>,
              ]} />
            </p>
            <div className={cardActions}>
              <Button size="sm" variant="secondary" className={canWrite ? "w-full" : "col-span-2 w-full"} aria-label={`Script ${t.username}`} onClick={() => setScriptFor(t)}>Script</Button>
              {canWrite && (
                <>
                  <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${t.username}`} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                  {/* Tombol terakhir ganjil selebar kartu, pola
                      OltManagement dan SpeedProfile. */}
                  <Button size="sm" variant="danger" className="col-span-2 w-full" aria-label={`Delete ${t.username}`} onClick={() => setDel(t)}>Delete</Button>
                </>
              )}
            </div>
          </MobileCard>
        )}
      />

      {drawer && <TunnelDrawer edit={drawer.edit} onClose={() => setDrawer(null)} />}
      {scriptFor && <ScriptModal tunnel={scriptFor} onClose={() => setScriptFor(null)} />}
      {del && (
        <Confirm
          title={`Delete tunnel ${del.username}?`}
          body="The certificate stays on the server, but the tunnel can no longer be used and its routes are withdrawn."
          action="Delete tunnel"
          onConfirm={() => delMut.mutate(del.id)}
          onClose={() => { setDel(null); delMut.reset(); }}
          busy={delMut.isPending}
          error={delMut.error?.message}
        />
      )}
    </div>
  );
}
