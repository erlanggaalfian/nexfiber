/** Settings -> VPN Tunnels: OpenVPN untuk MikroTik lokasi pelanggan.
 *  Status disinkronkan server tiap menit dari status log OpenVPN;
 *  halaman ini juga menyinkronkan saat dibuka.
 */
import {
  ArrowsClockwise, Check, Copy, DownloadSimple, MagnifyingGlass, Plus, ShieldCheck,
} from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { Confirm, Drawer, Field, InlineSettingCard, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, dashSr, rowActions, textareaInput, monoInput, kpiGrid4, kpiGrid5, monoNowrap, chipWrapRow, mutedText, toolbarRowCenter } from "../../components/crud";
import { BytesText, MasterListNote, NoticeBanner, PageTitle, PairedTime, StaleBanner, cidrRange, fmtAgo, fmtDateTime, hostTokenValid, nf, pluralUnit, retryRestoringFocus, unicastCidrValid, roleIs } from "../../components/data";
import { ModalShell, PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { useSearchParams } from "react-router";
import { SectionHeader } from "../../components/ui/SectionHeader";
import { StatCard } from "../../components/ui/StatCard";
import { TonePill } from "../../components/ui/StatusBadge";
import { ApiError, api, apiText, apiWithTotal, download, vpnListTruncation, type VpnList, type VpnTunnel } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { copyText } from "../../lib/clipboard";
import { shouldAutoFocus } from "../../lib/desktopFocus";
import { liveRowById } from "../../lib/formSchemas";

/* Kunci rute kanonis dari rentang CIDR bersama (putaran
   287): 10.10.0.0/024 dan 10.10.0.0/24 adalah rute yang
   sama, bukan perubahan. Rute warisan rusak memakai teks
   ter-trim sebagai kunci supaya tetap terbandingkan. */
const routeKey = (r: string) => {
  const range = cidrRange(r.trim());
  return range ? `${range.start}/${range.prefix}` : r.trim();
};
const routeKeys = (rs: string[]) => rs.map(routeKey).sort().join("\n");
const routeLinesOf = (v: string) => v.split("\n").map((r) => r.trim()).filter(Boolean);

/* Username kosong/spasi-saja (baris warisan impor) dinyatakan
   Tunnel #id, bukan kosong polos (putaran 651, pola User #id
   putaran 643): sel tabel, judul kartu mobile, aria-label aksi,
   judul drawer/modal/dialog hapus, dan pesan tumpang tindih
   rute semua memakai label ini. Nama bertepi spasi tampil
   hasil trim. */
const tunnelLabel = (t: { id: number; username: string }) =>
  t.username.trim() || `Tunnel #${t.id}`;

/* Skema per suntingan: username tersimpan (CN sertifikat,
   tidak bisa diubah) dan teks rute tersimpan persis lewat
   apa adanya supaya baris warisan hasil impor tidak
   mengunci suntingan; nilai baru tetap digerbangi penuh
   (putaran 279). */
const makeSchema = (edit: VpnTunnel | null) => z.object({
  /* Batas dinilai sesudah trim seperti nilai yang terkirim
     (submit men-trim username): username 64 karakter
     ber-spasi tepi lama ditolak mentah 65 di sini padahal
     backend menerima nilai ter-trimnya (putaran 277). */
  username: z.string()
    .refine((v) => v === edit?.username || v.trim().length >= 1, "Required")
    .refine((v) => v === edit?.username || v.trim().length <= 64, "At most 64 characters")
    .refine((v) => v === edit?.username || /^[A-Za-z0-9_-]+$/.test(v.trim()),
      "Only letters, numbers, hyphens, and underscores"),
  /* Karakter kontrol ditolak backend di pintu masuk
     (tidak punya bentuk aman di skrip .rsc dan
     chap-secrets): nyatakan di isian, bukan galat umum
     sesudah kirim (putaran 267). */
  /* Service backend menolak semua whitespace, bukan hanya
     kontrol: spasi di tengah kata sandi lama lolos skema
     ini lalu menjadi 422 umum (putaran 273). */
  /* Maksimum per code point seperti max_length backend,
     bukan satuan UTF-16 z.max (putaran 281). */
  password: z.string()
    .refine((v) => [...v].length <= 128, "At most 128 characters")
    .refine((v) => !/\s/.test(v), "Password must not contain spaces")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v), "Password must not contain control characters"),
  /* Batas dinilai dari daftar ternormalisasi yang
     terkirim (split, trim, buang kosong), bukan teks
     mentah: tempelan berbaris kosong dan spasi tepi lama
     ditolak padahal daftar terkirimnya sah (putaran 281). */
  routes: z.string().refine(
    (v) => v === (edit ? edit.routes.join("\n") : "")
      || v.split("\n").map((s) => s.trim()).filter(Boolean).join("\n").length <= 2000, "Too long"),
});
type Form = z.input<ReturnType<typeof makeSchema>>;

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

/* Status tunnel di luar kosakata backend (connected/disconnected)
   bukan "Disconnected": nilai asing tampil Unknown dengan nilai
   mentahnya untuk penelusuran, pola StatusCell kartu OLT
   (putaran 315). Terputus warn, bukan down: tunnel terputus
   bisa disengaja, alasan yang sama dengan KPI Terputus. */
function TunnelStatusPill({ status }: { status: string }) {
  if (status === "connected") return <TonePill tone="up">Connected</TonePill>;
  if (status === "disconnected") return <TonePill tone="warn">Disconnected</TonePill>;
  return (
    <TonePill tone="idle" title={status || undefined}>
      Unknown{status ? <span className="sr-only"> (device status: {status})</span> : null}
    </TonePill>
  );
}

function TunnelDrawer({ edit, onClose }: { edit: VpnTunnel | null; onClose: () => void }) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, watch, setValue, setError, setFocus, clearErrors } = useForm<Form>({
    resolver: zodResolver(makeSchema(edit)),
    mode: "onTouched",
    defaultValues: {
      username: edit?.username ?? "",
      password: "",
      routes: edit ? edit.routes.join("\n") : "",
    },
  });
  const save = useMutation({
    mutationFn: (f: Form) => {
      const v = makeSchema(edit).parse(f);
      const routes = v.routes.split("\n").map((r) => r.trim()).filter(Boolean);
      if (edit) {
        /* PATCH hanya field yang berubah (VpnTunnelUpdate
           PatchModel): rute yang tidak berubah tidak dikirim,
           jadi rute warisan hasil impor yang tidak lolos
           gerbang kini tidak menilai ulang dirinya menjadi
           422 pada suntingan kata sandi saja. Urutan baris
           bukan perubahan (backend menyimpan himpunan
           terurut) (putaran 279). */
        const routesChanged = routeKeys(routes) !== routeKeys(edit.routes);
        return api<VpnTunnel>(`/api/settings/vpn-tunnels/${edit.id}`, {
          method: "PATCH",
          json: { ...(routesChanged ? { routes } : {}), ...(v.password ? { password: v.password } : {}) },
        });
      }
      return api<VpnTunnel>("/api/settings/vpn-tunnels", {
        method: "POST",
        json: { username: v.username.trim(), password: v.password, routes },
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["vpn-tunnels"] });
      /* Skrip MikroTik memuat password/rute tunnel (putaran
         287): cache skrip lama tidak boleh tampil sebagai
         skrip kini sesudah simpan. */
      qc.invalidateQueries({ queryKey: ["vpn-script"] });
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

  const routesSame = edit
    ? routeKeys(routeLinesOf(watch("routes"))) === routeKeys(edit.routes)
    : false;
  const editDirty = edit ? !routesSame || watch("password") !== "" : formState.isDirty;
  /* Konflik suntingan bersamaan (putaran 285): rute yang
     diubah operator dan juga berubah di server sejak
     drawer dibuka dinyatakan, bukan ditimpa diam-diam. */
  const sortedRoutes = (rs: string[]) => routeKeys(rs);
  const liveRoutes = edit
    ? qc.getQueryData<VpnList>(["vpn-tunnels"])?.tunnels.find((t) => t.id === edit.id)?.routes
    : undefined;
  const conflict = edit !== null && !routesSame && liveRoutes !== undefined
    && sortedRoutes(liveRoutes) !== sortedRoutes(edit.routes)
    && sortedRoutes(liveRoutes) !== sortedRoutes(routeLinesOf(watch("routes")));
  /* Tunnel edit yang hilang dari daftar penuh selagi drawer
     terbuka dinyatakan dan menahan simpan (putaran 297,
     pola drawer Settings putaran 294): liveRoutes undefined
     lama membuat konflik mati dan PATCH baris terhapus
     berakhir galat umum tanpa banner. Daftar terpotong
     tidak bisa membuktikan tunnel hilang. */
  const listCache = qc.getQueryData<VpnList>(["vpn-tunnels"]);
  const editGone = !!edit && !!listCache && !vpnListTruncation(listCache)
    && !listCache.tunnels.some((t) => t.id === edit.id);
  /* Duplikat username mode buat dinilai langsung (putaran
     299, pola duplicateBlock drawer Settings putaran 298):
     penilaian lama hanya berjalan saat Simpan ditekan,
     jadi tunnel senama yang dibuat operator lain selagi
     drawer buat terbuka baru dinyatakan sesudah kirim.
     Daftar terpotong tidak memvonis username bebas:
     ia menahan dengan sebab belum terverifikasi, sama
     seperti pemeriksaan saat kirim di bawah. */
  const watchedUsername = watch("username").trim().toLowerCase();
  const dupBlock = !edit && watchedUsername !== "" && listCache
    && listCache.tunnels.some((t) => t.username.toLowerCase() === watchedUsername)
    ? "A VPN tunnel with this username already exists"
    : undefined;
  const incompleteBlock = !edit && watchedUsername !== "" && vpnListTruncation(listCache)
    ? "The tunnel list is incomplete, so this username cannot be checked for duplicates yet"
    : undefined;
  /* Vonis bebas tumpang tindih rute dari daftar terpotong
     sama tidak terbuktinya (putaran 311, pola overlapBlock
     pool putaran 301): pemeriksaan rute saat kirim di
     bawah hanya menahan tabrakan positif dari baris
     termuat, jadi rute yang menabrak tunnel di luar
     baris termuat lama terkirim menjadi konflik umum
     backend. Add memang tertahan saat daftar terpotong,
     tetapi suntingan rute tidak pernah tertahan dan
     daftar bisa menjadi terpotong selagi drawer terbuka
     (penyegaran 15 detik). Tabrakan positif tetap bukti
     dan disebut persis saat kirim; yang ditahan hanya
     vonis bebasnya, dan hanya untuk rute sah yang
     berubah (rute tidak sah punya galat isiannya
     sendiri). */
  const liveRouteLines = routeLinesOf(watch("routes"));
  const liveRoutesChanged = !edit || routeKeys(liveRouteLines) !== routeKeys(edit.routes);
  const liveRouteRanges = liveRouteLines.map((r) => cidrRange(r));
  const liveRouteHit = (() => {
    if (!listCache || liveRouteRanges.some((r) => r === null)) return false;
    const overlaps = (a: { start: number; end: number }, b: { start: number; end: number }) =>
      a.start <= b.end && b.start <= a.end;
    const subnetRange = cidrRange(listCache.subnet);
    if (subnetRange && liveRouteRanges.some((r) => r !== null && overlaps(r, subnetRange))) return true;
    return listCache.tunnels
      .filter((t) => t.id !== edit?.id)
      .some((t) => t.routes.some((route) => {
        const range = cidrRange(route);
        return range !== null && liveRouteRanges.some((r) => r !== null && overlaps(r, range));
      }));
  })();
  const routesBlock = vpnListTruncation(listCache) && liveRoutesChanged
    && liveRouteLines.length > 0 && liveRouteRanges.every((r) => r !== null) && !liveRouteHit
    ? "The tunnel list is incomplete, so these routes cannot be checked for overlaps yet. Keep the current routes or try again when the full list loads."
    : undefined;
  const drawerBlock = dupBlock ?? incompleteBlock ?? routesBlock;
  /* Sebab kaki hanya yang belum tampil (putaran 590, pola
     speed profile putaran 589): duplikat dan daftar
     terpotong tampil sebagai galat isian Username, rute
     belum terverifikasi sebagai galat isian Routes, dan
     baris hilang sebagai banner, jadi kaki tinggal keadaan
     belum berubah. Penahan Save tetap drawerBlock penuh. */
  const footerBlock = edit && !editDirty ? "No changes to save yet." : undefined;
  return (
    <Drawer
      title={edit ? `Edit ${tunnelLabel(edit)}` : "Add VPN tunnel"}
      onClose={onClose}
      dirty={editDirty}
      disabled={editGone || drawerBlock !== undefined || (edit ? !editDirty : false)}
      disabledReason={footerBlock}
      onSubmit={handleSubmit((f) => {
        if (editGone) return;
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
          /* Daftar terpotong plafon 5.000 (putaran 288):
             tidak menemukan duplikat di baris termuat bukan
             bukti username bebas, jadi kirim ditahan sebagai
             belum terverifikasi, bukan diakui aman. */
          if (vpnListTruncation(listNow)) {
            setError("username", { message: "The tunnel list is incomplete, so this username cannot be checked for duplicates yet" });
            setFocus("username");
            return;
          }
        }
        // Password baru dan rute CIDR divalidasi sebagai galat
        // isian dengan fokus ke isiannya, bukan pesan umum sesudah
        // permintaan terkirim.
        /* Panjang per code point seperti min_length
           backend, bukan satuan UTF-16 (putaran 281). */
        if ((edit ? f.password.length > 0 : true) && [...f.password].length < 6) {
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
        /* Pemeriksaan rute hanya bila daftar rute berubah
           (atau buat baru): rute warisan yang tidak berubah
           tidak dikirim PATCH, jadi tidak boleh mengunci
           suntingan kata sandi (putaran 279). */
        const routesChanged = !edit
          || routeKeys(routeLines) !== routeKeys(edit.routes);
        if (routesChanged) {
        const badRoute = routeLines.find((r) => r.length > 43 || !unicastCidrValid(r));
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
          const key = routeKey(r);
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
          const toRange = (cidr: string) => cidrRange(cidr);
          const mine = routeLines.map(toRange).filter((r): r is { start: number; end: number; prefix: number } => r !== null);
          const overlaps = (a: { start: number; end: number }, b: { start: number; end: number }) =>
            a.start <= b.end && b.start <= a.end;
          const subnetRange = toRange(listData.subnet);
          const hitSubnet = subnetRange && routeLines.find((r) => { const range = toRange(r); return range !== null && overlaps(range, subnetRange); });
          if (hitSubnet) {
            setError("routes", { message: `Route "${hitSubnet}" overlaps the VPN subnet ${listData.subnet}` });
            setFocus("routes");
            return;
          }
          const hitOther = listData.tunnels
            .filter((t) => t.id !== edit?.id)
            .flatMap((t) => t.routes.map((r) => ({ tunnel: tunnelLabel(t), route: r, range: toRange(r) })))
            .find((o) => o.range !== null && mine.some((m) => overlaps(m, o.range!)));
          if (hitOther) {
            setError("routes", { message: `Route overlaps route ${hitOther.route} of tunnel ${hitOther.tunnel}` });
            setFocus("routes");
            return;
          }
          /* Daftar terpotong plafon 5.000 (putaran 288):
             rute tunnel di luar baris termuat tidak ikut
             dinilai, jadi tidak adanya tabrakan di baris
             termuat bukan bukti rute bebas. Suntingan kata
             sandi saja tidak masuk cabang ini karena rute
             tidak berubah. */
          if (vpnListTruncation(listData)) {
            setError("routes", { message: "The tunnel list is incomplete, so route overlaps with tunnels beyond the loaded rows cannot be checked yet" });
            setFocus("routes");
            return;
          }
        }
        }
        save.mutate(f);
      })}
      busy={save.isPending}
      error={save.error?.message}
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This tunnel no longer appears in the list. It may have been deleted while you were editing, so it cannot be saved from here. Close this drawer and refresh the list.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This tunnel's routes changed on the server while you were editing. Saving sends only your changed routes and overwrites the server routes; review before saving.</NoticeBanner>}
      <Field label="Username (certificate CN)" required error={formState.errors.username?.message ?? dupBlock ?? incompleteBlock}
             hint={edit ? "The username is the certificate CN and cannot be changed; create a new tunnel if another name is needed." : undefined}>
        <input
          className={monoInput}
          autoFocus={shouldAutoFocus()}
          autoComplete="off"
          spellCheck={false}
          autoCapitalize="none" autoCorrect="off"
          placeholder="Example: mikrotik-3"
          disabled={!!edit}
          {...register("username")}
        />
      </Field>
      {/* PasswordInput bersama (tombol mata) seperti drawer settings
          lain; shouldDirty wajib supaya Simpan dan guard buang
          perubahan menyala saat password baru diketik. */}
      <Field label={edit ? "New password (leave blank to keep)" : "Password"} required={!edit} error={formState.errors.password?.message}
             /* Batas 128 dinyatakan di muka setoken petunjuk
                 password Users dan auth: skema menegakkannya,
                 petunjuk lama hanya menyebut minimum dan
                 tanpa spasi (putaran 348). */
             hint="6 to 128 characters, without spaces.">
        <PasswordInput id="vpn-password" label="Password" value={watch("password") ?? ""}
                       onChange={(v) => setValue("password", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      <Field label="Routes (one CIDR per line)" error={formState.errors.routes?.message ?? routesBlock}>
        {/* Token textarea bersama: token input ber-tinggi tetap
            membuat rows mati dan kotak CIDR setinggi satu baris
            (putaran 125); mono seperti kolom Rute tabelnya. */}
        <textarea
          className={`${textareaInput} font-mono-num`}
          autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off"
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
    /* apiText bersama (putaran 287): 401 kembali ke login
       dan galat memakai bentuk bersama, bukan fetch mentah. */
    queryFn: () => apiText(`/api/settings/vpn-tunnels/${tunnel.id}/mikrotik-script`),
    /* Skrip memuat rute, host, dan token unduh sertifikat:
       perubahan tunnel/host oleh operator lain selagi modal
       terbuka lama tidak terlihat dan Salin menyalin skrip
       basi seolah terkini (putaran 297). */
    refetchInterval: 15_000,
  });
  /* Tunnel terhapus selagi modal terbuka: bacaan ulang
     menjawab 404, dan skrip lama di cache tidak boleh
     disalin/diunduh sebagai skrip tunnel yang sudah tidak
     ada (putaran 297). Galat lain tetap banner basi. */
  const scriptGone = script.isError && script.error instanceof ApiError && script.error.status === 404;
  const dl = useMutation({
    mutationFn: () => download(
      `/api/settings/vpn-tunnels/${tunnel.id}/mikrotik-script`,
      `setup-VPN-Nexfiber-${tunnel.username.trim() || `tunnel-${tunnel.id}`}.rsc`),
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
  const scriptError = scriptGone
    ? "This tunnel no longer appears in the list, so its script cannot be copied or downloaded from here."
    : copyFailed
    ? (script.isFetching ? "The latest script is still loading; wait for it before copying."
      : script.data ? "Failed to copy the script. Download the .rsc file or copy the text manually." : "The script has not loaded yet, there is nothing to copy.")
    : dl.error?.message ?? null;
  return (
    <ModalShell title={`MikroTik script for ${tunnelLabel(tunnel)}`} onClose={onClose} closeLabel="Close"
                error={scriptError}
                extra={(
                  <span className="flex flex-wrap gap-x-2 gap-y-3">
                    <Button
                      variant="primary"
                      blocked={scriptGone || !script.data || script.isFetching}
                      aria-label={scriptGone ? "Copy script: this tunnel no longer appears in the list" : !script.data ? "Copy script: script not loaded yet" : script.isFetching ? "Copy script: the latest script is still loading" : undefined}
                      onClick={() => {
                        /* Skrip segar masih dimuat sesudah simpan
                           tunnel/host: data lama tidak boleh tersalin
                           seolah skrip terbaru (putaran 289, menutup
                           celah F287-29 — blocked tetap bisa diklik). */
                        if (scriptGone || !script.data || script.isFetching) { setCopyFailed(true); return; }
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
                    <Button busy={dl.isPending} blocked={scriptGone}
                            aria-label={scriptGone ? "Download .rsc: this tunnel no longer appears in the list" : undefined}
                            onClick={() => { if (!scriptGone) dl.mutate(); }}>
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
      {script.data && script.isFetching && (
        <NoticeBanner tone="neutral" role="status" className="mb-4">Loading the latest script…</NoticeBanner>
      )}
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
           cobalt tenggelam di latar banner. Try Again yang
           berhasil melepas banner ini bersama tombol yang
           terfokus, jadi fokus jatuh ke body tepat saat skrip
           pulih di dialog yang masih terbuka; helper bersama
           memindahkannya ke kontrol aktif pertama dialog hanya
           bila fokus sungguh sudah di body (putaran 522). */
        <NoticeBanner tone="down" flex>
          {script.error.message}
          <Button size="sm" variant="secondary" className="ml-auto" aria-label="Try Again loading the script" onClick={(e) => void retryRestoringFocus(() => script.refetch(), e.currentTarget.closest('[role="dialog"]'))} busy={script.isFetching}>Try Again</Button>
        </NoticeBanner>
      ) : (
        <>
          {/* Refresh gagal dengan skrip lama di cache tidak
              menghapus skripnya: Salin dan Download tetap bekerja
              atas teks yang tampil, kebasiannya dinyatakan
              banner basi (putaran 129). */}
          {scriptGone ? (
            <NoticeBanner tone="warn" role="status" className="mb-4">
              This tunnel no longer appears in the list. It may have been deleted while this dialog was open, so the script below is no longer current. Close this dialog and refresh the list.
            </NoticeBanner>
          ) : script.isError && <StaleBanner className="mb-4" onRetry={() => script.refetch()} busy={script.isFetching} />}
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
          <pre tabIndex={0} role="region" aria-label="MikroTik script contents" className="max-h-96 overflow-auto overscroll-x-contain rounded-md bg-sunken p-3.5 font-mono-num text-xs whitespace-pre-wrap break-words">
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
  const canWrite = roleIs(me.role, "superadmin");
  const qc = useQueryClient();
  const [drawer, setDrawer] = useState<{ edit: VpnTunnel | null } | null>(null);
  const [del, setDel] = useState<VpnTunnel | null>(null);
  const [scriptFor, setScriptFor] = useState<VpnTunnel | null>(null);
  const [host, setHost] = useState<string | null>(null);
  const [savedHost, setSavedHost] = useState<string | null>(null);
  /* Nilai server saat suntingan host dimulai: perubahan
     host oleh operator lain selagi isian disunting lama
     tertimpa diam-diam oleh Simpan (putaran 293, pola
     CWMP URL TR-069). */
  const [hostBase, setHostBase] = useState<string | null>(null);

  const list = useQuery({
    queryKey: ["vpn-tunnels"],
    /* Plafon daftar master berlaku juga di sini (putaran
       288): halaman tunnels berplafon 5.000 dan header
       X-Total-Count menyatakan total sebenarnya, jadi
       header dibaca lewat apiWithTotal dan disimpan di
       bentuk VpnList yang sama untuk setQueryData jalur
       settings. */
    queryFn: () => apiWithTotal<VpnList>("/api/settings/vpn-tunnels")
      .then(({ data, total }) => ({ ...data, header_total: total })),
    /* Dialog hapus menilai baris hidup (putaran 291) dan
       banner konflik drawer membaca daftar yang sama
       (putaran 293): penyegaran dipercepat selagi salah
       satunya terbuka. */
    refetchInterval: del || drawer ? 15_000 : 30_000,
  });
  /* Add tunnel menilai username duplikat dan tumpang tindih
     rute dari daftar termuat: selama daftar belum tiba atau
     gagal tanpa data, Add terhalang berpenjelasan (pola
     guardListReason tab OLT, putaran 285). Daftar terpotong
     plafon 5.000 (putaran 288) sama tidak utuhnya: duplikat
     di luar baris termuat tidak terlihat, jadi Add tidak
     boleh mengaku aman dari daftar tak utuh. */
  const truncation = vpnListTruncation(list.data);
  const [addTunnelNote, setAddTunnelNote] = useState(false);
  const addTunnelReason = list.isPending
    ? "The tunnel list is still loading. Wait until it arrives, then add."
    : list.isError && !list.data
      ? "The tunnel list failed to load, so duplicate usernames and overlapping routes cannot be checked yet. Try again first."
      : truncation
        ? `The tunnel list is incomplete (first ${nf.format(truncation.shown)} of ${nf.format(truncation.total)} loaded), so duplicate usernames and overlapping routes cannot be checked yet.`
        : null;
  const [syncNote, setSyncNote] = useState(false);
  /* Hitungan unknown hasil sync (VpnSyncOut backend putaran
     316): banner sukses menyebutnya apa adanya supaya tunnel
     berstatus asing tidak terbaca bersih hanya karena sync
     berhasil; KPI Unknown di bawah menilai daftar segarnya. */
  const [syncUnknown, setSyncUnknown] = useState(0);
  const sync = useMutation({
    mutationFn: () => api<{ unknown?: number }>("/api/settings/vpn-tunnels/sync", { method: "POST" }),
    onMutate: () => { setSyncNote(false); setSyncUnknown(0); },
    // Sukses tidak lagi diam dan tidak jauh: banner status di slot
    // yang sama dengan banner galatnya, tepat di bawah pemicu di
    // judul halaman; toast pojok bawah lama terpisah dari pemicu
    // sementara gagalnya menempel di dekat pemicu (putaran 125).
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["vpn-tunnels"] });
      setSyncUnknown(data.unknown ?? 0);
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
    /* Bentuk VpnList yang sama dengan query daftar supaya
       setQueryData di bawah tidak mengubah bentuk cache;
       respons PUT tidak membawa header, header_total null
       dan kelengkapan dinilai dari total badan (putaran 288). */
    mutationFn: (server_host: string) => apiWithTotal<VpnList>("/api/settings/vpn-tunnels/settings", {
      method: "PUT", json: { server_host },
    }).then(({ data, total }) => ({ ...data, header_total: total })),
    onSuccess: (data, server_host) => {
      qc.setQueryData(["vpn-tunnels"], data);
      qc.invalidateQueries({ queryKey: ["vpn-script"] });
      setSavedHost(data.server_host);
      setHostBase(data.server_host);
      /* Isian hanya kembali mengikuti data bila isinya masih
         nilai yang baru disimpan: ketikan selagi PUT berjalan
         lama terhapus diam-diam oleh setHost(null)
         (putaran 285). */
      setHost((cur) => (cur !== null && cur.trim() === server_host ? null : cur));
    },
  });

  const d = list.data;
  const hostConflict = host !== null && hostBase !== null && !!d
    && d.server_host !== hostBase && d.server_host !== host.trim();
  /* Pencarian/halaman daftar tunnel di alamat {q, page}
     (putaran 285, pola device TR-069 putaran 283): daftar
     global per lokasi MikroTik lama tampil seluruhnya tanpa
     cara menyaring atau konteks yang bertahan refresh. */
  const [params, setParams] = useSearchParams();
  const qParam = [...(params.get("q") ?? "")].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  const rawPage = Number(params.get("page"));
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  const writeParams = (q: string, pg: number) => {
    const p = new URLSearchParams();
    if (q !== "") p.set("q", q);
    if (pg > 1) p.set("page", String(pg));
    setParams(p, { replace: true });
  };
  useEffect(() => {
    const p = new URLSearchParams();
    if (qParam !== "") p.set("q", qParam);
    if (page > 1) p.set("page", String(page));
    if (params.toString() !== p.toString()) setParams(p, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const [search, setSearch] = useState(qParam);
  const searchRef = useRef<HTMLInputElement>(null);
  useEffect(() => { setSearch(qParam); }, [qParam]);
  useEffect(() => {
    if (search === qParam) return;
    const t = setTimeout(() => writeParams(search, 1), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search]);
  const TUNNELS_PER_PAGE = 25;
  const needle = qParam.trim().toLowerCase();
  const filtered = (d?.tunnels ?? []).filter((t) => needle === ""
    || t.username.toLowerCase().includes(needle)
    || (t.client_ip ?? "").includes(needle)
    || (t.tunnel_ip ?? "").includes(needle)
    || t.routes.some((r) => r.includes(needle)));
  const total = filtered.length;
  const pages = Math.max(1, Math.ceil(total / TUNNELS_PER_PAGE));
  const pageNow = Math.min(page, pages);
  useEffect(() => { if (page > pages) writeParams(qParam, pages); }, [page, pages]); // eslint-disable-line react-hooks/exhaustive-deps
  const pageRows = filtered.slice((pageNow - 1) * TUNNELS_PER_PAGE, pageNow * TUNNELS_PER_PAGE);
  const clearSearch = () => { setSearch(""); writeParams("", 1); searchRef.current?.focus(); };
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
    data: d ? pageRows : undefined,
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
            {/* Drawer, skrip, dan konfirmasi hapus dibuka manual
                dari keadaan halaman ini, bukan Dialog.Trigger
                Radix, jadi pemicunya menyatakan haspopup dan
                expanded dialognya sendiri seperti pemicu kepala
                bersama (putaran 370, pola putaran 369). Add yang
                terhalang hanya memunculkan nota sebab, bukan
                dialog, jadi ia tidak mengklaim haspopup. */}
            {!(list.isSuccess && (d?.tunnels.length ?? 0) === 0) && (
              <Button variant="primary" data-add-tunnel blocked={addTunnelReason !== null}
                      aria-label={addTunnelReason ? `Add tunnel: ${addTunnelReason}` : undefined}
                      aria-haspopup={addTunnelReason ? undefined : "dialog"}
                      aria-expanded={addTunnelReason ? undefined : drawer !== null && drawer.edit === null}
                      onClick={() => (addTunnelReason ? setAddTunnelNote(true) : setDrawer({ edit: null }))}>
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
      {addTunnelNote && addTunnelReason && (
        <NoticeBanner tone="neutral" role="status" className="mb-6">{addTunnelReason}</NoticeBanner>
      )}
      {sync.isError && (
        <NoticeBanner tone="down" className="mb-6">
          Failed to sync status: {sync.error.message}
        </NoticeBanner>
      )}
      {syncNote && !sync.isError && (
        <NoticeBanner tone="neutral" role="status" className="mb-6">
          Tunnel status synced.{syncUnknown > 0 && <> <span className="font-mono-num">{nf.format(syncUnknown)}</span> {pluralUnit("tunnel", syncUnknown)} {syncUnknown === 1 ? "has" : "have"} an unrecognized status.</>}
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
      {/* Ubin kelima hanya bila ada tunnel berstatus asing
          (putaran 317): grid ikut melebar ke lima kolom supaya
          ubin Subnet tidak jatuh sendirian ke baris kedua di
          desktop; nada idle selaras pill Unknown per tunnel
          (putaran 315), bukan warn Terputus. */}
      <div className={d && d.unknown > 0 ? kpiGrid5 : kpiGrid4}>
        {/* Konteks satu bahasa dengan kartu TR-069: label dan angka
            saja menyisakan dasar kartu kosong dan makna angkanya
            harus ditebak dari labelnya (putaran 133). */}
        <StatCard label="Total tunnels" value={d ? nf.format(d.total) : "—"} emptyReason="count not read yet" loading={list.isPending} context="registered tunnels" />
        <StatCard label="Connected" value={d ? nf.format(d.connected) : "—"} emptyReason="count not read yet" loading={list.isPending} context="active OpenVPN sessions" />
        {/* Nada perhatian hanya saat ada tunnel terputus, pola KPI
            LOS Detail OLT: angka nol tetap netral, tunnel terputus
            bisa disengaja jadi warnanya peringatan, bukan merah. */}
        <StatCard label="Disconnected" value={d ? nf.format(d.disconnected) : "—"} emptyReason="count not read yet" tone={d && d.disconnected > 0 ? "warn" : undefined} loading={list.isPending} context="without an active session" />
        {d && d.unknown > 0 && (
          <StatCard label="Unknown" value={nf.format(d.unknown)} emptyReason="count not read yet" tone="idle" context="unrecognized tunnel status" />
        )}
        {/* Subnet panjang: ukuran kecil supaya tidak terpotong di ubin mobile. */}
        <StatCard label="Subnet" value={d?.subnet ?? "—"} emptyReason="subnet not read yet" smallValue loading={list.isPending} context="tunnel IP range" />
      </div>

      <InlineSettingCard
        title="OpenVPN public host"
        label="Host the MikroTik connects to"
        value={host ?? d?.server_host ?? ""}
        onChange={(v) => { if (host === null) setHostBase(d?.server_host ?? ""); setHost(v); if (saveHost.isError) saveHost.reset(); }}
        saved={saveHost.isSuccess && host === null && savedHost !== null && d?.server_host === savedHost}
        placeholder="Example: vpn.example.com"
        disabled={!canWrite || !d}
        canWrite={canWrite}
        /* Perbandingan berubah dan validitas menilai nilai
           terkirim (ter-trim), bukan mentah: spasi tepi
           lama menyalakan Simpan untuk PUT yang identik
           (putaran 281). */
        saveDisabled={!d || host === null || host.trim() === "" || host.trim() === d?.server_host
          || !hostTokenValid((host ?? "").trim(), false) || [...(host ?? "").trim()].length > 255}
        saveReason={!d ? "VPN data has not been read yet, so the host cannot be saved yet."
          : host !== null && host.trim() === "" ? "Host must not be empty."
          : host !== null && host.trim() !== d?.server_host && !hostTokenValid(host.trim(), false) ? "Host must be a valid hostname or unicast IPv4 address, not a loopback address."
          : host !== null && [...host.trim()].length > 255 ? "Host must be at most 255 characters."
          : "No changes to save yet."}
        busy={saveHost.isPending}
        onSave={() => host && saveHost.mutate(host.trim())}
        error={saveHost.error?.message ?? null}
        banner={hostConflict ? (
          <NoticeBanner tone="warn" role="status" className="mb-4">
            The public host changed on the server while you were editing (now <span className="font-mono-num">{d?.server_host}</span>). Saving overwrites it; review before saving.
          </NoticeBanner>
        ) : undefined}
        note={!canWrite ? <p className={`mt-2 ${mutedText}`}>Global VPN tunnels and hosts can only be changed by a Superadmin.</p> : undefined}
      />

      {/* Judul bagian terlihat seperti tiga tabel TR-069: tabel
          ini satu-satunya di Settings yang langsung mengikuti
          kartu pengaturan tanpa kepala bagian (putaran 125). */}
      <SectionHeader title="VPN tunnel list" className="mb-4" />
      {/* Nota daftar terpotong pola bersama (putaran 288):
          hanya tampil bila total global melebihi baris
          termuat; pencarian halaman ini menyaring baris
          termuat saja, jadi petunjuknya menyebut cakupan
          itu apa adanya. */}
      <MasterListNote list={d ? { items: d.tunnels, total: truncation?.total ?? d.total } : undefined}
                      noun="VPN tunnels"
                      hint="Search and duplicate checks cover only the loaded tunnels; the server still checks the full list."
                      className="mb-4" />
      <div className={toolbarRowCenter}>
        <SearchField value={search} onChange={setSearch} maxLength={200}
                     placeholder="Search username, IP, or route…" ariaLabel="Search username, IP, or route…: Search VPN tunnels by username, client or tunnel IP, or route"
                     inputRef={searchRef}
                     wrapperClassName="relative block w-full sm:max-w-sm" />
        {/* Syarat tampil dari needle tertrim yang menyaring
            daftar, bukan qParam mentah: q hanya-spasi lama
            memunculkan tombol ini di atas daftar tak tersaring
            (putaran 309). Ukuran md quiet setoken Clear search
            toolbar daftar lain: sm lama satu-satunya yang
            tenggelam di baris isian cari yang sama. */}
        {/* Selagi muat awal berjalan atau galat awal tanpa
            data, Clear ikut tampil (putaran 583, pola tab
            ONU List 582): di mobile tombol ini membungkus
            ke baris sendiri di bawah isian cari 44px plus
            celah 16px, jadi kemunculannya sesudah data
            tiba menggeser isi halaman turun 60px (terukur
            live q=mikrotik 390px: isian y637 tanpa Clear
            selagi skeleton, Clear x20 y717 sesudah tiba);
            galat awal tersaring juga memegang Clear
            toolbar. Hasil kosong yang sudah tiba tetap
            hanya Clear empty state. Pencarian lokal, jadi
            tidak ada placeholder antar kata kunci. */}
        {needle !== "" && (total > 0 || list.isPending
          || (list.isError && !list.data)) && (
          <Button variant="quiet" onClick={clearSearch}>Clear search</Button>
        )}
      </div>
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
        /* Vonis tersaring dari needle tertrim yang menyaring
           daftar, bukan qParam mentah: q hanya-spasi lama
           mengaku tidak ada tunnel yang cocok padahal
           saringannya kosong dan daftarnya memang belum ada
           tunnel (putaran 309). Istilah yang dikutip bentuk
           tertrimnya, bukan spasi tepinya. */
        empty={needle !== ""
          ? truncation
            ? `No loaded tunnels match "${qParam.trim()}". The tunnel list is incomplete, so the tunnel may exist beyond the loaded rows.`
            : `No tunnels match "${qParam.trim()}".`
          : "No VPN tunnels yet."}
        /* Kosong tersaring berikon kaca pembesar seperti daftar
           pencarian lain (Configured, TR-069 devices, tab
           VLAN): ikon judul halaman lama membuat hasil
           saringan kosong terbaca daftar kosong sungguhan;
           kosong tanpa saringan tetap ShieldCheck judul
           halaman (putaran 147, diselaraskan 309). */
        emptyIcon={needle !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <ShieldCheck size={22} aria-hidden />}
        /* Aksi tunggal keadaan kosong fiber ukuran md seperti
           daftar Settings lain: secondary lama satu-satunya
           yang tenggelam di tengah kartu kosong (putaran 309,
           pola putaran 113). */
        emptyAction={needle !== ""
          ? <Button variant="fiber" onClick={clearSearch}>Clear search</Button>
          : canWrite ? <Button variant="primary" data-add-tunnel aria-haspopup="dialog" aria-expanded={drawer !== null && drawer.edit === null} onClick={() => setDrawer({ edit: null })}><Plus size={14} /> Add tunnel</Button> : undefined}
        loadingText="Loading VPN tunnels"
        row={(t: VpnTunnel) => (
          <tr key={t.id}>
            <td className="text-center"><TunnelStatusPill status={t.status} /></td>
            <td className="font-mono-num font-medium break-words">{tunnelLabel(t)}</td>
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
                <Button size="sm" variant="quiet" aria-label={`Script ${tunnelLabel(t)}`} aria-haspopup="dialog" aria-expanded={scriptFor?.id === t.id} onClick={() => setScriptFor(t)}>Script</Button>
                {canWrite && (
                  <>
                    <Button size="sm" variant="quiet" aria-label={`Edit ${tunnelLabel(t)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === t.id} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                    <Button size="sm" variant="dangerQuiet" aria-label={`Delete ${tunnelLabel(t)}`} aria-haspopup="dialog" aria-expanded={del?.id === t.id} onClick={() => setDel(t)}>Delete</Button>
                  </>
                )}
              </div>
            </td>
          </tr>
        )}
        card={(t: VpnTunnel) => (
          <MobileCard key={t.id}>
            {/* Kepala kartu MobileCardHead bersama (putaran 235). */}
            <MobileCardHead title={tunnelLabel(t)} mono>
              <TunnelStatusPill status={t.status} />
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
              <Button size="sm" variant="secondary" className={canWrite ? "w-full" : "col-span-2 w-full"} aria-label={`Script ${tunnelLabel(t)}`} aria-haspopup="dialog" aria-expanded={scriptFor?.id === t.id} onClick={() => setScriptFor(t)}>Script</Button>
              {canWrite && (
                <>
                  <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${tunnelLabel(t)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === t.id} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                  {/* Tombol terakhir ganjil selebar kartu, pola
                      OltManagement dan SpeedProfile. */}
                  <Button size="sm" variant="danger" className="col-span-2 w-full" aria-label={`Delete ${tunnelLabel(t)}`} aria-haspopup="dialog" aria-expanded={del?.id === t.id} onClick={() => setDel(t)}>Delete</Button>
                </>
              )}
            </div>
          </MobileCard>
        )}
      />

      {d && (
        /* Total footer adalah hasil saring klien: nota daftar
           terpotong menyebut cakupan saring selagi pencarian
           aktif, bukan mengaku totalnya jumlah termuat
           (putaran 323, pola tab VLAN dan device TR-069). */
        <PageFooter from={total === 0 ? 0 : (pageNow - 1) * TUNNELS_PER_PAGE + 1}
                    to={Math.min(pageNow * TUNNELS_PER_PAGE, total)} total={total} unit="tunnel"
                    totalNote={truncation ? `${needle !== "" ? "matching the search in the loaded list" : "loaded"} (list incomplete: first ${nf.format(truncation.shown)} of ${nf.format(truncation.total)}).` : undefined}>
          {pages > 1 && <Pagination page={pageNow} pages={pages} onPage={(pg) => writeParams(qParam, pg)} label="VPN tunnel pagination" />}
        </PageFooter>
      )}

      {drawer && <TunnelDrawer edit={drawer.edit} onClose={() => setDrawer(null)} />}
      {scriptFor && <ScriptModal tunnel={scriptFor} onClose={() => setScriptFor(null)} />}
      {del && (() => {
        /* Dialog hapus menilai baris hidup (putaran 291,
           pola Settings putaran 290): status koneksi kini
           disebut apa adanya dan baris hilang tertahan. */
        const liveDel = liveRowById(list.data?.tunnels, del.id);
        const delGone = !!list.data && !vpnListTruncation(list.data) && liveDel === undefined;
        const delShown = liveDel ?? del;
        return (
        <Confirm
          title={`Delete tunnel ${tunnelLabel(delShown)}?`}
          body={delGone ? "This tunnel no longer appears in the list, so it cannot be deleted from here. Close this dialog and refresh the list." : `The certificate stays on the server, but the tunnel can no longer be used and its routes are withdrawn.${delShown.status === "connected" ? " This tunnel is currently connected." : ""}`}
          action="Delete tunnel"
          /* Baris hilang sudah kalimat badan, sebab kaki yang
             sama dibuang (putaran 594). */
          disabled={delGone}
          onConfirm={() => delMut.mutate(delShown.id)}
          onClose={() => { setDel(null); delMut.reset(); }}
          busy={delMut.isPending}
          error={delMut.error?.message}
        />
        );
      })()}
    </div>
  );
}
