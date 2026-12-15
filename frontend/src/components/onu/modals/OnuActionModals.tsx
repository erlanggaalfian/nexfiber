/** Satu tempat yang merender modal aksi ONU mana pun + memanggil API-nya.
 *
 *  Halaman Detail ONU hanya menyimpan `state` modal (`setModal({ kind: ... })`) dan merender
 *  komponen ini sekali — tidak ada 20 blok `{open && <Modal .../>}` di halaman.
 *
 *  Semua aksi tulis device lewat `useOnuAction().run` (POST .../actions/{kind} + confirm:true).
 *  `Update location details` lewat `PUT .../location` karena hanya menyentuh database.
 *  Pesan 501/4xx dari server ditampilkan apa adanya sebagai pesan error modal.
 */
import {
  ArrowClockwise, ArrowCounterClockwise, ArrowsClockwise, ArrowsLeftRight, Barcode,
  Cube, Gauge, IdentificationCard, MapPin, Network, PhoneCall,
  PhoneDisconnect, PlugsConnected, Power, Prohibit, Swap, Tag, Television, Trash, WifiHigh,
} from "@phosphor-icons/react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, type OnuDetail } from "../../../lib/api";
import { actionTitle } from "../../../lib/actionTitles";
import { JobTrace, inkText, mutedText } from "../../crud";
import { kindIs } from "../../data";
import {
  useOnuAction, type ActionKind, type ActionResult, type LocationBody,
} from "../../../lib/onuActions";
import { AttachedVlansModal } from "./AttachedVlansModal";
import {
  ExternalIdModal, OnuTypeModal, ReplaceSnModal, SpeedProfileModal,
} from "./BasicModals";
import { ConfirmActionModal, type ConfirmKind } from "./ConfirmActionModal";
import { EthPortModal } from "./EthPortModal";
import { LocationModal } from "./LocationModal";
import { ModalShell } from "./ModalShell";
import { MoveModal } from "./MoveModal";
import { OnuModeModal } from "./OnuModeModal";
import { IptvModal, MgmtIpModal, VoipEnableModal } from "./ServiceModals";
import { WifiPortModal } from "./WifiPortModal";

export type OnuModalState =
  | { kind: "attached-vlans" }
  | { kind: "onu-mode" }
  | { kind: "location" }
  | { kind: "eth-port"; port: number; link?: string | null }
  | { kind: "wifi-port"; port: number }
  | { kind: "onu-type" }
  | { kind: "external-id" }
  | { kind: "speed-profile" }
  | { kind: "replace-sn" }
  | { kind: "mgmt-ip" }
  | { kind: "move" }
  | { kind: "voip-enable"; port: number; ports?: number }
  | { kind: "voip-disable"; port: number }
  | { kind: "iptv" }
  | { kind: ConfirmKind };

/** Ikon header tiap modal aksi (pola SmartOLT §15.3): Phosphor 16px, dirender
 *  ModalShell di dalam tile 32px tint fiber. Disalurkan lewat `common()` ke
 *  komponen modal yang meneruskan prop sisa (`...c`) ke ModalShell, dan langsung
 *  ke ModalShell yang dirender inline di file ini. */
const ACTION_ICON: Record<string, ReactNode> = {
  "attached-vlans": <Tag size={16} aria-hidden />,
  "onu-mode": <ArrowsLeftRight size={16} aria-hidden />,
  location: <MapPin size={16} aria-hidden />,
  "eth-port": <PlugsConnected size={16} aria-hidden />,
  "wifi-port": <WifiHigh size={16} aria-hidden />,
  "onu-type": <Cube size={16} aria-hidden />,
  "external-id": <IdentificationCard size={16} aria-hidden />,
  "speed-profile": <Gauge size={16} aria-hidden />,
  "replace-sn": <Barcode size={16} aria-hidden />,
  "mgmt-ip": <Network size={16} aria-hidden />,
  move: <Swap size={16} aria-hidden />,
  "voip-enable": <PhoneCall size={16} aria-hidden />,
  "voip-disable": <PhoneDisconnect size={16} aria-hidden />,
  iptv: <Television size={16} aria-hidden />,
  reboot: <ArrowClockwise size={16} aria-hidden />,
  disable: <Prohibit size={16} aria-hidden />,
  enable: <Power size={16} aria-hidden />,
  "resync-config": <ArrowsClockwise size={16} aria-hidden />,
  "restore-factory": <ArrowCounterClockwise size={16} aria-hidden />,
  delete: <Trash size={16} aria-hidden />,
};

/** Data ONU yang dibutuhkan modal — subset detail halaman, bukan tipe penuh, supaya kontrak
 *  halaman tidak ikut berubah tiap field baru datang. */
export type ModalOnu = {
  id: number;
  serial_number: string;
  onu_type_id: number | null;
  external_id: string | null;
  olt_id: number;
  olt_name: string;
  slot: number;
  port: number;
  /** Posisi ONU di PON (onu_index) untuk gerbang kapasitas
      PON tujuan modal pindah (putaran 269). */
  onu_index?: number | null;
  onu_mode: string | null;
  wan_mode: string | null;
  /** Asal nilai mode: `default` = bawaan backend, belum terbaca CLI. */
  onu_mode_source?: "cli" | "default" | "tr069";
  wan_mode_source?: "cli" | "default" | "tr069";
  /** VLAN WAN nyata device (kolom `wan_vlan`), bukan diambil dari daftar VLAN terpasang. */
  wan_vlan?: number | null;
  pppoe_username?: string | null;
  /** Hanya dikirim backend untuk role manager; undefined/null = tidak boleh/tidak ada. */
  pppoe_password?: string | null;
  config_method?: string | null;
  wan_ip_address?: string | null;
  /** OLT nonaktif (putaran 282): aksi perangkat ditolak backend
   *  409, jadi modalnya terhalang beralasan di muka. */
  olt_is_active?: boolean;
  /** Trio statis tersimpan (putaran 282) untuk prefill modal
   *  Mode ONU dan Mgmt IP; null = belum terbukti. */
  wan_subnet_mask?: string | null;
  wan_gateway?: string | null;
  wan_dns?: string | null;
  wan_dns_secondary?: string | null;
  mgmt_subnet_mask?: string | null;
  mgmt_gateway?: string | null;
  mgmt_ip_mode: string | null;
  mgmt_vlan?: number | null;
  wan_remote_access?: boolean;
  ip_address: string | null;
  download_profile_name: string | null;
  upload_profile_name: string | null;
  download_speed_profile_id: number | null;
  upload_speed_profile_id: number | null;
  zone_id: number | null;
  splitter_id: number | null;
  splitter_port: number | null;
  name: string | null;
  customer_name: string | null;
  /* Customer ID tersimpan (putaran 379): diteruskan ke
     LocationModal sebagai nilai awal field Customer ID. */
  customer_id: string | null;
  address: string | null;
  contact: string | null;
  latitude: number | null;
  longitude: number | null;
  attached_vlans: number[];
  /** Nomor VLAN primer ONU (`vlan_number` detail): gerbang egress
   *  eth/wifi backend menghitung pemakaian ONU ini sendiri sebagai
   *  bukti, jadi VLAN primer/terpasang tetap boleh dipilih walau
   *  `has_egress` penambahan false (putaran 280). */
  primary_vlan?: number | null;
  /** Indeks service-port tercatat (`index_recorded` Detail ONU):
   *  false menahan pengurangan Attached VLANs (putaran 280). */
  service_index_recorded?: boolean;
  /** Konfigurasi port terakhir ditulis Nexfiber (lihat OnuDetail.port_configs);
   *  diteruskan apa adanya ke modal Eth/WiFi sebagai `current`. */
  port_configs?: OnuDetail["port_configs"];
  /** Hasil parse description device (putaran 285): petunjuk
   *  fallback LocationModal untuk Address/Zone/Splitter,
   *  sejajar kartu identitas yang menampilkannya saat
   *  master kosong. */
  device_metadata?: { zone?: string | null; address?: string | null; splitter?: string | null } | null;
};

export function OnuActionModals(
  { state, onu, onClose, onDone }:
  {
    state: OnuModalState | null;
    onu: ModalOnu;
    onClose: () => void;
    /** Dipanggil setelah aksi sukses — halaman memakai ini untuk pesan status. */
    onDone?: (kind: string, r: ActionResult | null) => void;
  },
) {
  const { actions, options, run, location, support } = useOnuAction(onu.id, state !== null);
  /* Callback mutasi milik instance ONU lama tidak boleh
     mengisi job/galat atau memanggil onDone di halaman ONU
     baru sesudah navigasi: instance ini di-key per onu.id
     di halaman, dan penjaga mounted membungkam callback
     yang tiba sesudah unmount (putaran 285). */
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  const [err, setErr] = useState<string | null>(null);
  /** Job yang baru dibuat dari kind job — modal tidak ditutup sampai pengguna
   *  menutup dialog status job ini, supaya sukses/gagal job benar-benar terlihat
   *  (sebelumnya modal menutup saat job dibuat dan hasilnya tidak terlihat). */
  const [job, setJob] = useState<{ kind: string; r: ActionResult } | null>(null);
  if (state === null) return null;

  const close = () => { setErr(null); setJob(null); onClose(); };
  const fail = (e: unknown) =>
    setErr(e instanceof ApiError || e instanceof Error ? e.message : "Action failed");

  const act = (kind: ActionKind, body?: Record<string, unknown>) => {
    setErr(null);
    run.mutate({ kind, body }, {
      onSuccess: (r) => {
        if (!mountedRef.current) return;
        // ok:false = HTTP 200 dengan hasil gagal (OLT menolak perintah): modal
        // TETAP terbuka dengan error menonjol, bukan ditutup sebagai sukses.
        if (!r.ok) { setErr(r.detail ?? "The OLT rejected the command"); return; }
        // Kind job: tampilkan status job dulu, onDone baru dipanggil saat dialog
        // status ditutup (termasuk untuk delete, supaya navigasi tidak terjadi
        // sebelum pengguna melihat hasil job).
        if (r.job_id != null) { setJob({ kind, r }); return; }
        onDone?.(kind, r); close();
      },
      onError: (e) => { if (mountedRef.current) fail(e); },
    });
  };
  const saveLocation = (body: LocationBody) => {
    setErr(null);
    location.mutate(body, {
      onSuccess: () => { if (!mountedRef.current) return; onDone?.("location", null); close(); },
      onError: (e) => { if (mountedRef.current) fail(e); },
    });
  };

  /* Kind yang tidak tercantum di respons actions yang BERHASIL dimuat
     bukan "masih memuat": dukungan dinyatakan tidak ada apa adanya,
     bukan teks memuat selamanya dengan tombol mati tanpa sebab
     (putaran 257). null hanya selagi query actions belum selesai. */
  const sup = (kind: ActionKind) => support(kind)?.supported ?? (actions.isSuccess ? false : null);
  const note = (kind: ActionKind) => support(kind)?.note
    ?? (actions.isSuccess && !support(kind) ? "This action is not listed by the server." : null);
  // Keadaan query pilihan diteruskan ke modal pemakainya: selama
  // pending, daftar kosong berarti memuat, bukan kosong atau
  // stale (pola OptionsState putaran 124, putaran 125).
  /* VLAN yang sudah terpasang/primer di ONU ini: gerbang egress
     eth/wifi backend menghitung pemakaian ONU ini sendiri,
     jadi nomor ini tetap boleh dipilih di modal port walau
     has_egress penambahan false (putaran 280). */
  const installedVlans = [...onu.attached_vlans,
    ...(onu.primary_vlan != null ? [onu.primary_vlan] : [])];
  const optionsState = {
    isPending: options.isPending,
    error: options.error?.message ?? null,
    isFetching: options.isFetching,
    onRetry: () => options.refetch(),
  };
  /** Tanpa subtitle identitas: modal `replace-sn` dan `move` sudah
   *  menampilkan identitasnya sebagai baris berlabel di badan modal
   *  ("Serial Number saat ini", "PON saat ini"), jadi subtitle di kepala hanya
   *  mengulang nilai yang sama. Ikon disalurkan ke semua modal lewat
   *  prop ini; semua komponen modal kini meneruskannya ke ModalShell. */
  // Galat query actions atau config-options dinyatakan di modal dengan
  // Coba lagi, bukan form aktif dengan pilihan kosong tanpa sebab.
  // Lokasi tidak memakai daftar actions (PUT location langsung), jadi
  // hanya galat options yang menahannya; modal tanpa pilihan select
  // (konfirmasi, ganti serial number, pindah PON) tidak ditahan galat
  // options yang tidak mereka pakai.
  const needsOptions = ["attached-vlans", "onu-mode", "location", "eth-port", "wifi-port", "onu-type", "speed-profile"]
    .includes(state.kind);
  const failedSupport = state.kind !== "location" && actions.isError ? actions
    : needsOptions && options.isError ? options : null;
  /* Galat sesudah data pernah termuat (mis. refetch latar gagal 422
     selagi operator mengisi form): form TIDAK diganti shell galat,
     karena isian yang sudah diketik akan hilang. Galat diteruskan
     ke ModalShell modal itu sendiri: kirim terblokir, galat + Coba
     lagi tampil di footer, isian tetap utuh (putaran 257). Shell
     galat penuh hanya untuk kegagalan muat pertama tanpa data. */
  const supportErr = failedSupport && failedSupport.data !== undefined ? {
    supportError: `Failed to load action data: ${failedSupport.error?.message ?? "unknown error"}`,
    onRetrySupport: () => Promise.all([actions.refetch(), options.refetch()]),
    supportRetryBusy: actions.isFetching || options.isFetching,
  } : undefined;
  /* OLT nonaktif menolak semua aksi perangkat 409 di backend
     (job maupun langsung, putaran 282): modalnya terhalang
     beralasan di muka. External ID murni database (jalur
     update_info sebelum gerbang OLT) dan lokasi tidak memakai
     common(), jadi keduanya tetap jalan. */
  const oltBlocked = onu.olt_is_active === false
    ? `OLT ${onu.olt_name} is inactive. Enable the OLT before running device actions.`
    : null;
  const common = (kind: ActionKind) => ({
    supported: sup(kind), note: note(kind), busy: run.isPending, error: err, onClose: close,
    icon: ACTION_ICON[kind], ...supportErr,
    blockedReason: kind === "external-id" ? null : oltBlocked,
  });
  if (failedSupport && !supportErr) {
    return (
      <ModalShell title={actionTitle(state.kind)} icon={ACTION_ICON[state.kind]}
                  onClose={close} closeLabel="Close"
                  supportError={`Failed to load action data: ${failedSupport.error?.message ?? "unknown error"}`}
                  onRetrySupport={() => Promise.all([actions.refetch(), options.refetch()])} supportRetryBusy={actions.isFetching || options.isFetching}>
        <p className={mutedText}>
          Action support and form options could not be confirmed yet, so this action cannot be run yet.
        </p>
      </ModalShell>
    );
  }

  if (job !== null) {
    // Judul memakai label Indonesia yang sama dengan judul modal asalnya
    // (modul bersama lib/actionTitles.ts, dipakai juga Logs.tsx); kind tak
    // dikenal tetap tampil mentah. Id job dipertahankan di judul.
    const label = actionTitle(job.kind);
    return (
      <ModalShell title={`Job ${label} #${job.r.job_id}`} icon={ACTION_ICON[job.kind]}
                  onClose={() => { onDone?.(job.kind, job.r); close(); }}
                  closeLabel="Close">
        <p className={inkText}>{job.r.detail ?? `Job ${label} created.`}</p>
        <JobTrace jobId={job.r.job_id ?? null} />
      </ModalShell>
    );
  }

  switch (state.kind) {
    case "attached-vlans":
      return (
        <AttachedVlansModal {...common("attached-vlans")} options={options.data} optionsState={optionsState}
          current={onu.attached_vlans} indexRecorded={onu.service_index_recorded}
          onSubmit={(vlans) => act("attached-vlans", { vlans })} />
      );
    case "onu-mode":
      // Mode ONU/Setup WAN dua jalur: OMCI memakai sintaks produksi
      // SmartOLT (pppoe 1, ip-host 1) sebagai job onu_mode, TR-069
      // lewat ACS. Formulir penuh tampil untuk keduanya; metode
      // awal mengikuti metode ONU sekarang.
      return (
        <OnuModeModal {...common("onu-mode")} supported={options.isPending ? null : true} note={null}
          options={options.data} optionsState={optionsState} oltId={onu.olt_id}
          current={{
            wan_vlan: onu.wan_vlan ?? null,
            attached_vlans: onu.attached_vlans,
            onu_mode: onu.onu_mode,
            wan_mode: onu.wan_mode,
            onu_mode_source: onu.onu_mode_source,
            wan_mode_source: onu.wan_mode_source,
            pppoe_username: onu.pppoe_username,
            pppoe_password: onu.pppoe_password,
            config_method: kindIs(onu.config_method, "tr069") ? "tr069" : "omci",
            wan_ip: onu.wan_ip_address ?? null,
            wan_subnet_mask: onu.wan_subnet_mask ?? null,
            wan_gateway: onu.wan_gateway ?? null,
            wan_dns: onu.wan_dns ?? null,
            wan_dns_secondary: onu.wan_dns_secondary ?? null,
            wan_remote_access: onu.wan_remote_access ? "any" : "disabled",
          }}
          onSubmit={(body) => act("onu-mode", { ...body })} />
      );
    case "location":
      return (
        <LocationModal options={options.data} optionsState={optionsState} busy={location.isPending} error={err} onClose={close} deviceName={onu.name} descriptionMeta={onu.device_metadata} {...supportErr}
          supported={options.isPending ? null : true}
          icon={ACTION_ICON["location"]}
          current={{
            zone_id: onu.zone_id, splitter_id: onu.splitter_id, splitter_port: onu.splitter_port,
            /* Formulir mulai dari customer_name saja
               (putaran 283): nama OLT sebagai petunjuk,
               bukan ikut tersimpan sebagai nama master
               saat field lain diubah. */
            customer_name: onu.customer_name, customer_id: onu.customer_id,
            address: onu.address, contact: onu.contact,
            latitude: onu.latitude, longitude: onu.longitude,
          }}
          onSubmit={saveLocation} />
      );
    case "eth-port":
      return (
        <EthPortModal {...common("eth-port")} options={options.data} optionsState={optionsState}
          installedVlans={installedVlans}
          port={state.port} link={state.link}
          current={onu.port_configs?.eth?.[String(state.port)] ?? undefined}
          onSubmit={(body) => act("eth-port", { ...body })} />
      );
    case "wifi-port":
      return (
        <WifiPortModal {...common("wifi-port")} options={options.data} optionsState={optionsState} installedVlans={installedVlans} port={state.port}
          current={onu.port_configs?.wifi?.[String(state.port)] ?? undefined}
          clearSupported={oltBlocked ? false : sup("wifi-clear")}
          onClear={(port) => act("wifi-clear", { port })}
          onSubmit={(body) => act("wifi-port", { ...body })} />
      );
    case "onu-type":
      return (
        <OnuTypeModal {...common("onu-type")} options={options.data} optionsState={optionsState} current={onu.onu_type_id}
          onSubmit={(body) => act("onu-type", { ...body })} />
      );
    case "external-id":
      return (
        <ExternalIdModal {...common("external-id")} current={onu.external_id}
          onSubmit={(body) => act("external-id", { ...body })} />
      );
    case "speed-profile":
      return (
        <SpeedProfileModal {...common("speed-profile")} options={options.data} optionsState={optionsState}
          current={{ download: onu.download_speed_profile_id, upload: onu.upload_speed_profile_id }}
          currentName={{ download: onu.download_profile_name, upload: onu.upload_profile_name }}
          onSubmit={(body) => act("speed-profile", { ...body })} />
      );
    case "replace-sn":
      return (
        <ReplaceSnModal {...common("replace-sn")} currentSn={onu.serial_number}
          onSubmit={(body) => act("replace-sn", { ...body })} />
      );
    case "mgmt-ip":
      return (
        <MgmtIpModal {...common("mgmt-ip")} oltId={onu.olt_id}
          current={{ mode: onu.mgmt_ip_mode, ip: onu.ip_address,
                     subnet: onu.mgmt_subnet_mask ?? null,
                     gateway: onu.mgmt_gateway ?? null,
                     mgmtVlan: onu.mgmt_vlan ?? null,
                     wanRemote: onu.wan_remote_access ?? false }}
          onSubmit={(body) => act("mgmt-ip", { ...body })} />
      );
    case "voip-enable":
      return (
        <VoipEnableModal {...common("voip-enable")} port={state.port}
          onSubmit={(body) => act(body.mode === "enable" ? "voip-enable" : "voip-disable", { port: body.port })} />
      );
    case "voip-disable":
      return (
        <ModalShell title="Disable VoIP" action="Yes, turn it off" warn {...common("voip-disable")}
          onSubmit={() => act("voip-disable", { port: state.port })}>
          <p className={inkText}>The VoIP service on this ONU will be turned off.</p>
        </ModalShell>
      );
    case "move":
      return (
        <MoveModal {...common("move")} oltId={onu.olt_id}
          currentSlot={onu.slot} currentPort={onu.port} splitterId={onu.splitter_id}
          onSubmit={(body) => act("move", { ...body })} />
      );
    case "iptv":
      if (sup("iptv") === false) {
        return (
          <ModalShell title="IPTV (Coming Soon)" icon={ACTION_ICON["iptv"]} onClose={close} closeLabel="Close">
            <p className={mutedText}>{note("iptv") ?? "This feature is not available yet."}</p>
          </ModalShell>
        );
      }
      return (
        <IptvModal {...common("iptv")}
          onSubmit={(body) => act("iptv", { ...body })} />
      );
    default:
      return (
        <ConfirmActionModal kind={state.kind} serial={onu.serial_number}
          {...common(state.kind)} onConfirm={(kind, body) => act(kind, body)} />
      );
  }
}
