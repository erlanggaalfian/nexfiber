/** Update location details — acuan `updateLocationDetails`. Hanya kolom database
 *  (`PUT /api/onus/{id}/location`), jadi perubahannya langsung berlaku tanpa job perangkat.
 *
 *  `Splitter port` mengikuti kapasitas splitter terpilih (`ports`), bukan angka bebas, dan
 *  daftar splitter disaring ke zone terpilih bila splitter-nya memang punya zone. */
import { useState, type ReactNode } from "react";
import { decimalInRange, parseDecimal } from "../../../lib/decimal";
import type { LocationBody, OnuConfigOptions } from "../../../lib/onuActions";
import { ModalShell, Row, Select, field } from "./ModalShell";
import { Button } from "../../ui/button";

type Form = {
  zone_id: string; splitter_id: string; splitter_port: string;
  customer_name: string; address: string; contact: string; latitude: string; longitude: string;
};

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));

export function LocationModal(
  { options, current, busy, error, onClose, onSubmit, icon, supported }:
  {
    options: OnuConfigOptions | undefined;
    current: Partial<Record<keyof Form, unknown>>;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    /** null selagi pilihan zona dan splitter belum termuat: Simpan mati. */
    supported?: boolean | null;
    onClose: () => void;
    onSubmit: (body: LocationBody) => void;
  },
) {
  const [f, setF] = useState<Form>({
    zone_id: str(current.zone_id), splitter_id: str(current.splitter_id),
    splitter_port: str(current.splitter_port),
    customer_name: str(current.customer_name), address: str(current.address),
    contact: str(current.contact),
    latitude: str(current.latitude), longitude: str(current.longitude),
  });
  const [geoMsg, setGeoMsg] = useState("");
  const [geoBusy, setGeoBusy] = useState(false);
  const set = (k: keyof Form, v: string) => setF((p) => ({ ...p, [k]: v }));

  // Splitter terpasang tetap ditawarkan walau zonanya berbeda dari zona
  // terpilih: menyaringnya keluar membuat select menampilkan "Tanpa
  // splitter" padahal ONU terikat splitter itu (mis. splitter terdaftar
  // di zona Wonogiri, ONU di zona Wuryantoro).
  const splitters = (options?.splitters ?? []).filter(
    (s) => f.zone_id === "" || s.zone_id === null || String(s.zone_id) === f.zone_id
      || String(s.id) === f.splitter_id,
  );
  const picked = splitters.find((s) => String(s.id) === f.splitter_id);
  const pickedZoneName = picked?.zone_id != null
    ? (options?.zones ?? []).find((z) => z.id === picked.zone_id)?.name
    : undefined;
  const zoneMismatch = picked !== undefined && picked.zone_id !== null
    && f.zone_id !== "" && String(picked.zone_id) !== f.zone_id;
  const portCount = picked?.ports ?? 0;

  const num = (v: string) => (v.trim() === "" ? null : Number(v));
  const text = (v: string) => (v.trim() === "" ? null : v.trim());
  const hasCoords = f.latitude.trim() !== "" && f.longitude.trim() !== "";
  // Koordinat tidak valid tidak boleh diam-diam jadi null saat submit: matikan Save
  // sampai diperbaiki. Sama untuk splitter port di bawah 1. Desimal
  // koma diterima ("-7,123456"), sama seperti drawer Splitter/Zona.
  const coordOk = decimalInRange;
  // Pasangan wajib lengkap: latitude tanpa longitude (atau sebaliknya) bisa tersimpan
  // dan tautan peta tidak bisa dipakai — keduanya terisi atau keduanya kosong.
  const coordsValid = coordOk(f.latitude, -90, 90) && coordOk(f.longitude, -180, 180)
    && (f.latitude.trim() === "") === (f.longitude.trim() === "");
  const portValid = f.splitter_port.trim() === ""
    || (f.splitter_id !== "" && Number.isInteger(Number(f.splitter_port)) && Number(f.splitter_port) >= 1);
  // Alasan Simpan mati tampil di bawah isian penyebabnya, pola Field settings.
  const pairIncomplete = (f.latitude.trim() === "") !== (f.longitude.trim() === "");
  const latError = !coordOk(f.latitude, -90, 90)
    ? "Lintang harus angka -90 sampai 90."
    : pairIncomplete && f.latitude.trim() === "" ? "Isi Lintang dan Bujur sekaligus, atau kosongkan keduanya." : undefined;
  const lonError = !coordOk(f.longitude, -180, 180)
    ? "Bujur harus angka -180 sampai 180."
    : pairIncomplete && f.longitude.trim() === "" ? "Isi Lintang dan Bujur sekaligus, atau kosongkan keduanya." : undefined;
  const portError = !portValid
    ? (f.splitter_id === "" ? "Pilih splitter dulu untuk mengisi port." : "Port splitter harus bilangan bulat 1 atau lebih.")
    : undefined;

  const locate = () => {
    if (geoBusy) return;
    if (!navigator.geolocation) {
      setGeoMsg("Peramban tidak mendukung lokasi.");
      return;
    }
    setGeoBusy(true);
    setGeoMsg("Mengambil lokasi…");
    navigator.geolocation.getCurrentPosition(
      (p) => {
        setF((prev) => ({
          ...prev,
          latitude: p.coords.latitude.toFixed(6),
          longitude: p.coords.longitude.toFixed(6),
        }));
        setGeoMsg("");
        setGeoBusy(false);
      },
      // Pesan mentah peramban (e.message) tidak ditampilkan: selalu kalimat
      // Indonesia yang sama, supaya operator tahu yang harus diperiksa (izin lokasi).
      () => { setGeoMsg("Lokasi tidak bisa diambil. Periksa izin lokasi peramban."); setGeoBusy(false); },
      { enableHighAccuracy: true, timeout: 10_000 },
    );
  };

  const dirty = JSON.stringify(f) !== JSON.stringify({ zone_id: str(current.zone_id), splitter_id: str(current.splitter_id), splitter_port: str(current.splitter_port), customer_name: str(current.customer_name), address: str(current.address), contact: str(current.contact), latitude: str(current.latitude), longitude: str(current.longitude) });

  return (
    <ModalShell title="Perbarui detail lokasi" icon={icon} action="Simpan" busy={busy} error={error} dirty={dirty} supported={supported}
                onClose={onClose} disabled={!dirty || !coordsValid || !portValid}
                onSubmit={() => onSubmit({
                  zone_id: num(f.zone_id), splitter_id: num(f.splitter_id),
                  splitter_port: num(f.splitter_port),
                  customer_name: text(f.customer_name), address: text(f.address),
                  contact: text(f.contact),
                  latitude: parseDecimal(f.latitude), longitude: parseDecimal(f.longitude),
                })}>
      <Row label="Zona">
        <Select value={f.zone_id} placeholder="Tanpa zona" label="Zona" autoFocus
                onChange={(v) => setF((p) => ({ ...p, zone_id: v, splitter_id: "", splitter_port: "" }))}>
          {(options?.zones ?? []).map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
        </Select>
      </Row>
      <Row label="Splitter"
           hint={zoneMismatch ? `Splitter ini terdaftar di zona ${pickedZoneName ?? "lain"}, bukan zona terpilih.` : undefined}>
        <Select value={f.splitter_id} placeholder="Tanpa splitter" label="Splitter"
                onChange={(v) => setF((p) => ({ ...p, splitter_id: v, splitter_port: "" }))}>
          {splitters.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </Select>
      </Row>
      <Row label="Port splitter" error={portError}
           hint={f.splitter_id === "" ? "Pilih splitter dulu untuk mengisi port."
             : portCount === 0 ? "Kapasitas splitter ini belum diisi, isi nomor port manual." : undefined}>
        {portCount > 0 ? (
          <Select value={f.splitter_port} placeholder="Tanpa port" label="Port splitter" mono
                  onChange={(v) => set("splitter_port", v)}>
            {Array.from({ length: portCount }, (_, i) => (
              <option key={i + 1} value={i + 1}>{i + 1}</option>
            ))}
          </Select>
        ) : (
          <input className={field} type="number" min={1} value={f.splitter_port}
                 disabled={f.splitter_id === ""}
                 placeholder={f.splitter_id === "" ? "Pilih splitter dulu…" : "Nomor port"}
                 aria-label="Port splitter" onChange={(e) => set("splitter_port", e.target.value)} />
        )}
      </Row>
      {/* Batas karakter sama dengan skema backend (nama 255, alamat
          500, kontak 100) supaya isian kepanjangan tertangkap di sini,
          bukan sebagai galat umum sesudah terkirim. */}
      <Row label="Nama pelanggan">
        <input className={field} value={f.customer_name} aria-label="Nama pelanggan" maxLength={255}
               onChange={(e) => set("customer_name", e.target.value)} />
      </Row>
      <Row label="Alamat atau komentar">
        <input className={field} value={f.address} aria-label="Alamat atau komentar" maxLength={500}
               onChange={(e) => set("address", e.target.value)} />
      </Row>
      <Row label="Kontak">
        <input className={field} value={f.contact} aria-label="Kontak" maxLength={100}
               onChange={(e) => set("contact", e.target.value)} />
      </Row>
      {/* Lintang dan Bujur sepasang: dua kolom mulai sm seperti drawer
          Zona dan Splitter, satu kolom di layar sempit. */}
      <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
        <Row label="Lintang" error={latError}>
          <input className={`${field} font-mono-num`} value={f.latitude} placeholder="-7.810000" aria-label="Lintang"
                 onChange={(e) => set("latitude", e.target.value)} />
        </Row>
        <Row label="Bujur" error={lonError}>
          <input className={`${field} font-mono-num`} value={f.longitude} placeholder="110.920000" aria-label="Bujur"
                 onChange={(e) => set("longitude", e.target.value)} />
        </Row>
      </div>
      {/* Tombol lokasi + tautan peta sebaris di bawah Bujur, sejajar tepi
          kiri isian (label Row kini di atas isian, bukan kolom samping). */}
      <div className="flex flex-wrap items-center gap-3">
        <Button size="md" busy={geoBusy} onClick={locate}>Ambil lokasi saat ini</Button>
        {hasCoords && coordsValid && (
          <a className="inline-flex min-h-11 items-center px-1 text-sm text-brand-text hover:underline" target="_blank" rel="noreferrer"
             href={`https://www.openstreetmap.org/?mlat=${parseDecimal(f.latitude)}&mlon=${parseDecimal(f.longitude)}#map=17/${parseDecimal(f.latitude)}/${parseDecimal(f.longitude)}`}>
            Buka di Peta
          </a>
        )}
        {geoMsg && <span className="text-xs text-muted" role={geoBusy ? "status" : "alert"}>{geoMsg}</span>}
      </div>
    </ModalShell>
  );
}
