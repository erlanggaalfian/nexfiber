/** Settings -> VPN Tunnels: OpenVPN untuk MikroTik lokasi pelanggan.
 *  Status disinkronkan server tiap menit dari status log OpenVPN;
 *  halaman ini juga menyinkronkan saat dibuka.
 */
import {
  ArrowsClockwise, Check, Copy, DownloadSimple, Plus, ShieldCheck,
} from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import {
  Confirm, Drawer, Field, InlineSettingCard, MobileCard, TableCard, cardActions, input, rowActions,
} from "../../components/crud";
import { PageTitle, fmtAgo, fmtDateTime, formatBytes, ipv4Valid, nf } from "../../components/data";
import { ModalShell, PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { StatCard } from "../../components/ui/StatCard";
import { TonePill } from "../../components/ui/StatusBadge";
import { api, download, getToken, type VpnList, type VpnTunnel } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { copyText } from "../../lib/clipboard";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const schema = z.object({
  username: z.string().min(1, "Wajib diisi").max(64, "Maksimal 64 karakter")
    .refine((v) => /^[A-Za-z0-9_-]+$/.test(v.trim()),
      "Hanya huruf, angka, strip, dan garis bawah"),
  password: z.string().max(128, "Maksimal 128 karakter"),
  routes: z.string().max(2000, "Terlalu panjang"),
});
type Form = z.input<typeof schema>;

/* Ukuran byte memakai formatBytes bersama di components/data.
   Arah trafik dari sudut server OpenVPN: bytes_in diterima server
   dari MikroTik, bytes_out dikirim server ke MikroTik, jadi labelnya
   masuk/keluar, bukan panah unduh/unggah yang sudutnya ambigu.
   Tiap arah satu segmen nowrap: bungkus baris hanya boleh jatuh di
   antara segmen, satuan tidak pernah yatim di baris sendiri
   (tangkapan putaran 51: "keluar 45,4 / MB" di sel TRAFIK). */
function TrafficText({ t }: { t: VpnTunnel }) {
  return (
    <>
      {/* Byte persis ikut terbaca pembaca layar: formatBytes
          membulatkan ke satu desimal. */}
      <span className="whitespace-nowrap">masuk {formatBytes(t.bytes_in)}{t.bytes_in !== null && <span className="sr-only"> ({nf.format(t.bytes_in)} byte)</span>}</span>
      {" · "}
      <span className="whitespace-nowrap">keluar {formatBytes(t.bytes_out)}{t.bytes_out !== null && <span className="sr-only"> ({nf.format(t.bytes_out)} byte)</span>}</span>
    </>
  );
}

function TunnelDrawer({ edit, onClose }: { edit: VpnTunnel | null; onClose: () => void }) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, watch, setValue, setError, setFocus } = useForm<Form>({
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

  return (
    <Drawer
      title={edit ? `Ubah ${edit.username}` : "Tambah tunnel VPN"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit((f) => {
        // Kata sandi baru dan rute CIDR divalidasi sebagai galat
        // isian dengan fokus ke isiannya, bukan pesan umum sesudah
        // permintaan terkirim.
        if (!edit && f.password.length < 6) {
          setError("password", { message: "Kata sandi minimal 6 karakter" });
          document.getElementById("vpn-password")?.focus();
          return;
        }
        const badRoute = f.routes.split("\n").map((r) => r.trim()).filter(Boolean)
          .find((r) => {
            const [ip, prefix] = r.split("/");
            return !ipv4Valid(ip ?? "") || !/^\d+$/.test(prefix ?? "") || Number(prefix) > 32;
          });
        if (badRoute) {
          setError("routes", { message: `Rute "${badRoute}" bukan CIDR yang sah, contoh 10.10.0.0/24` });
          setFocus("routes");
          return;
        }
        save.mutate(f);
      })}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Nama pengguna (CN sertifikat)" required error={formState.errors.username?.message}
             hint={edit ? "Nama pengguna adalah CN sertifikat dan tidak bisa diubah; buat tunnel baru bila perlu nama lain." : undefined}>
        <input
          className={input}
          autoFocus={shouldAutoFocus()}
          autoComplete="off"
          placeholder="Contoh: mikrotik-3"
          disabled={!!edit}
          {...register("username")}
        />
      </Field>
      {/* PasswordInput bersama (tombol mata) seperti drawer settings
          lain; shouldDirty wajib supaya Simpan dan guard buang
          perubahan menyala saat kata sandi baru diketik. */}
      <Field label={edit ? "Kata sandi baru (kosongkan bila tetap)" : "Kata sandi"} required={!edit} error={formState.errors.password?.message}>
        <PasswordInput id="vpn-password" label="Kata sandi" value={watch("password") ?? ""}
                       onChange={(v) => setValue("password", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      <Field label="Rute (satu CIDR per baris)" error={formState.errors.routes?.message}>
        <textarea
          className={input}
          rows={4}
          placeholder={"10.10.0.0/24\n192.168.10.0/24"}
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
      if (!res.ok) throw new Error(`Gagal memuat skrip (HTTP ${res.status})`);
      return res.text();
    },
  });
  const dl = useMutation({
    mutationFn: () => download(
      `/api/settings/vpn-tunnels/${tunnel.id}/mikrotik-script`,
      `setup-VPN-Nexfiber-${tunnel.username}.rsc`),
  });
  // Baca-saja: tanpa onSubmit kaki hanya "Tutup", "Salin skrip"
  // satu-satunya tombol utama (Drawer lama memberi tombol Simpan
  // yang sebenarnya menutup).
  return (
    <ModalShell title={`Skrip MikroTik ${tunnel.username}`} onClose={onClose} closeLabel="Tutup">
      <p className="mb-3 text-sm text-muted">
        Jalankan skrip ini di MikroTik (System, Scripts, atau tempel di terminal).
        Skrip mengunduh sertifikat, mengimpornya, lalu membuat klien OpenVPN.
      </p>
      {script.isPending ? (
        <p className="text-muted" role="status">Memuat skrip…</p>
      ) : script.isError ? (
        <p className="flex flex-wrap items-center gap-2 text-down" role="alert">
          {script.error.message}
          <Button size="sm" variant="quiet" aria-label="Coba lagi memuat skrip" onClick={() => script.refetch()} busy={script.isFetching}>Coba lagi</Button>
        </p>
      ) : (
        <pre className="max-h-96 overflow-auto rounded-sm bg-sunken p-3 font-mono text-xs whitespace-pre-wrap break-words">
          {script.data}
        </pre>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          variant="primary"
          blocked={!script.data}
          aria-label={!script.data ? "Salin skrip: skrip belum termuat" : undefined}
          onClick={() => {
            if (!script.data) { setCopyFailed(true); return; }
            /* Salin lewat copyText bersama: kegagalan clipboard
               (izin browser) dinyatakan, bukan diam-diam, dan
               penanda Tersalin kembali sesudah dua detik. */
            void copyText(script.data).then((ok) => {
              setCopied(ok);
              setCopyFailed(!ok);
              if (ok) window.setTimeout(() => setCopied(false), 2000);
            });
          }}
        >
          {copied ? <Check size={14} /> : <Copy size={14} />} {copied ? "Tersalin" : "Salin skrip"}
        </Button>
        <span className="sr-only" role="status">{copied ? "Skrip tersalin" : ""}</span>
        <Button busy={dl.isPending} onClick={() => dl.mutate()}>
          <DownloadSimple size={14} /> Unduh .rsc
        </Button>
      </div>
      {copyFailed && <p className="mt-2 text-sm text-down" role="alert">{script.data ? "Skrip gagal disalin. Unduh berkas .rsc atau salin teksnya manual." : "Skrip belum termuat, belum ada yang bisa disalin."}</p>}
      {dl.error && <p className="mt-2 text-sm text-down" role="alert">{dl.error.message}</p>}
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
  const sync = useMutation({
    mutationFn: () => api("/api/settings/vpn-tunnels/sync", { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["vpn-tunnels"] }),
  });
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
  const tableQuery = {
    isPending: list.isPending,
    isError: list.isError,
    isFetching: list.isFetching,
    error: list.error,
    data: d?.tunnels,
    dataUpdatedAt: list.dataUpdatedAt,
    refetch: list.refetch,
  };

  return (
    <div>
      <PageTitle title="VPN Tunnels" icon={<ShieldCheck size={16} aria-hidden />}
                 meta={d ? `OpenVPN ${d.server_host || "host belum diatur"}:${d.port} · subnet ${d.subnet}` : "OpenVPN"}>
        {canWrite && (
          <>
            <Button busy={sync.isPending} onClick={() => sync.mutate()}>
              <ArrowsClockwise size={14} /> Sinkronkan status
            </Button>
            <Button variant="primary" data-add-tunnel onClick={() => setDrawer({ edit: null })}>
              <Plus size={14} /> Tambah tunnel
            </Button>
          </>
        )}
      </PageTitle>

      {sync.isError && (
        <p role="alert" className="mb-4 rounded-xl border border-down/30 bg-down/10 px-4 py-3 text-sm text-down">
          Sinkronkan status gagal: {sync.error.message}
        </p>
      )}
      {d && !d.status_log_readable && (
        <p role="status" className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-warn/30 bg-warn/10 px-4 py-3 text-sm font-semibold text-warn">
          Log status OpenVPN tidak terbaca. Status tunnel di bawah adalah keadaan terakhir yang diketahui, bukan bacaan baru.
        </p>
      )}

      {/* gap-y lebih lega di mobile: StatCard pipih tanpa bantalan
          (putaran 57), jadi jarak antar baris KPI datang dari grid. */}
      <div className="mb-5 grid grid-cols-2 gap-x-4 gap-y-6 lg:grid-cols-4 lg:gap-4">
        <StatCard label="Total tunnel" value={d ? nf.format(d.total) : "—"} />
        <StatCard label="Terhubung" value={d ? nf.format(d.connected) : "—"} />
        <StatCard label="Terputus" value={d ? nf.format(d.disconnected) : "—"} />
        {/* Subnet panjang: ukuran kecil supaya tidak terpotong di ubin mobile. */}
        <StatCard label="Subnet" value={d?.subnet ?? "—"} smallValue />
      </div>

      <InlineSettingCard
        title="Host publik OpenVPN"
        label="Host yang dihubungi MikroTik"
        value={host ?? d?.server_host ?? ""}
        onChange={setHost}
        placeholder="vpn.example.com"
        disabled={!canWrite || !d}
        canWrite={canWrite}
        saveDisabled={!d || host === null || host.trim() === "" || host === d?.server_host}
        saveReason={!d ? "Data VPN belum terbaca, host belum dapat disimpan."
          : host !== null && host.trim() === "" ? "Host tidak boleh kosong."
          : "Belum ada perubahan untuk disimpan."}
        busy={saveHost.isPending}
        onSave={() => host && saveHost.mutate(host.trim())}
        error={saveHost.error?.message ?? null}
        note={!canWrite ? <p className="mt-2 text-sm text-muted">Tunnel dan host VPN global hanya bisa diubah Superadmin.</p> : undefined}
      />

      <TableCard
        caption="Daftar tunnel VPN"
        query={tableQuery}
        columns={[
          { label: "Status", className: "w-[13%]" },
          { label: "Nama pengguna", className: "w-[15%]" },
          { label: "IP klien", className: "w-[14%]" },
          { label: "IP tunnel", className: "w-[13%]" },
          { label: "Rute", className: "w-[13%]" },
          { label: "Trafik", className: "w-[17%]" },
          { label: "Aksi", className: "w-[15%] text-right" },
        ]}
        empty="Belum ada tunnel VPN."
        emptyAction={canWrite ? <Button variant="primary" data-add-tunnel onClick={() => setDrawer({ edit: null })}><Plus size={14} /> Tambah tunnel</Button> : undefined}
        loadingText="Memuat tunnel VPN"
        row={(t: VpnTunnel) => (
          <tr key={t.id}>
            <td><TonePill tone={t.status === "connected" ? "up" : "down"}>{t.status === "connected" ? "Terhubung" : "Terputus"}</TonePill></td>
            <td className="font-mono-num font-medium break-all">{t.username}</td>
            <td className="font-mono-num">{t.client_ip ?? "—"}</td>
            <td className="font-mono-num">{t.tunnel_ip ?? "—"}</td>
            <td>{t.routes.length ? <span className="font-mono-num break-words">{t.routes.join(", ")}</span> : "—"}</td>
            <td className="font-mono-num text-sm"><TrafficText t={t} /></td>
            <td>
              <div className={rowActions}>
                <Button size="sm" variant="quiet" aria-label={`Skrip ${t.username}`} onClick={() => setScriptFor(t)}>Skrip</Button>
                {canWrite && (
                  <>
                    <Button size="sm" variant="quiet" aria-label={`Ubah ${t.username}`} onClick={() => setDrawer({ edit: t })}>Ubah</Button>
                    <Button size="sm" variant="dangerQuiet" aria-label={`Hapus ${t.username}`} onClick={() => setDel(t)}>Hapus</Button>
                  </>
                )}
              </div>
            </td>
          </tr>
        )}
        card={(t: VpnTunnel) => (
          <MobileCard key={t.id}>
            <div className="flex items-center justify-between gap-2">
              <span className="min-w-0 font-mono-num font-medium break-all">{t.username}</span>
              <TonePill tone={t.status === "connected" ? "up" : "down"}>{t.status === "connected" ? "Terhubung" : "Terputus"}</TonePill>
            </div>
            <p className="font-mono-num mt-1 text-xs text-muted">
              {t.client_ip ?? "—"} · tunnel {t.tunnel_ip ?? "—"}
            </p>
            {/* Segmen meta utuh seperti kartu SpeedProfile: bungkus
                baris hanya jatuh di antara segmen, pemisah menempel
                pada segmen berikutnya. Bentuk lama menyisakan kata
                "saja" sendirian di baris kedua (tangkapan putaran
                57). Rute tetap boleh patah sesudah koma. */}
            <p className="mt-1 flex flex-wrap gap-x-1.5 text-xs text-muted">
              <span className="min-w-0 font-mono-num">{t.routes.length ? t.routes.join(", ") : "Tanpa rute"}</span>
              <span className="font-mono-num whitespace-nowrap">· <TrafficText t={t} /></span>
              {/* Waktu persis terlihat seperti kartu TR-069: title
                  relatif saja tidak terjangkau sentuhan. */}
              <span className="whitespace-nowrap">· terakhir <span className="font-mono-num" title={fmtAgo(t.last_seen_at)}>{fmtDateTime(t.last_seen_at)}</span></span>
            </p>
            <div className={cardActions}>
              <Button size="sm" variant="secondary" className={canWrite ? "w-full" : "col-span-2 w-full"} aria-label={`Skrip ${t.username}`} onClick={() => setScriptFor(t)}>Skrip</Button>
              {canWrite && (
                <>
                  <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${t.username}`} onClick={() => setDrawer({ edit: t })}>Ubah</Button>
                  {/* Tombol terakhir ganjil selebar kartu, pola
                      OltManagement dan SpeedProfile. */}
                  <Button size="sm" variant="danger" className="col-span-2 w-full" aria-label={`Hapus ${t.username}`} onClick={() => setDel(t)}>Hapus</Button>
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
          title={`Hapus tunnel ${del.username}?`}
          body="Sertifikat tetap ada di server, tetapi tunnel tidak bisa lagi dipakai dan rutenya dicabut."
          action="Hapus tunnel"
          onConfirm={() => delMut.mutate(del.id)}
          onClose={() => setDel(null)}
          busy={delMut.isPending}
          error={delMut.error?.message}
        />
      )}
    </div>
  );
}
