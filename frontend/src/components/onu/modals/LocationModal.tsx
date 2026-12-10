/** Update location details — acuan `updateLocationDetails`. Hanya kolom database
 *  (`PUT /api/onus/{id}/location`), jadi perubahannya langsung berlaku tanpa job device.
 *
 *  `Splitter port` mengikuti kapasitas splitter terpilih (`ports`), bukan angka bebas, dan
 *  daftar splitter disaring ke zone terpilih bila splitter-nya memang punya zone. */
import { useState, type ReactNode } from "react";
import { decimalInRange, decimalPlaces, parseDecimal } from "../../../lib/decimal";
import type { LocationBody, OnuConfigOptions } from "../../../lib/onuActions";
import { FilterStateNote } from "../../crud";
import { ModalShell, Row, Select, field, type OptionsState, monoField, type SupportErrProps } from "./ModalShell";
import { Button } from "../../ui/button";

type Form = {
  zone_id: string; splitter_id: string; splitter_port: string;
  customer_name: string; address: string; contact: string; latitude: string; longitude: string;
};

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));

export function LocationModal(
  { options, optionsState, current, busy, error, onClose, onSubmit, icon, supported, supportError, onRetrySupport, supportRetryBusy }:
  SupportErrProps & {
    options: OnuConfigOptions | undefined;
    optionsState?: OptionsState;
    current: Partial<Record<keyof Form, unknown>>;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    /** null selagi pilihan zone dan splitter belum termuat: Simpan mati. */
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

  // Splitter terpasang tetap ditawarkan walau zone-nya berbeda dari zone
  // terpilih: menyaringnya keluar membuat select menampilkan "Tanpa
  // splitter" padahal ONU terikat splitter itu (mis. splitter terdaftar
  // di zone Wonogiri, ONU di zone Wuryantoro).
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
  // Port tersimpan di atas kapasitas splitter tidak ada di daftar
  // opsi: select lama menampilkannya sebagai "No port" padahal ONU
  // terikat port itu (putaran 253).
  const savedPortNum = Number(f.splitter_port);
  const savedPortOverCapacity = portCount > 0 && f.splitter_port.trim() !== ""
    && (!Number.isInteger(savedPortNum) || savedPortNum < 1 || savedPortNum > portCount);
  /* Kombinasi yang backend update_info pasti tolak tidak boleh
     ikut terkirim lalu berakhir galat umum: port di atas kapasitas,
     port terisi selagi kapasitas splitter belum diatur (backend
     menolak port tanpa kapasitas), splitter terpasang tanpa zone
     (PUT eksplisit zone null ditolak), zone yang berbeda dari
     zone splitter, dan splitter tersimpan yang tidak ada lagi di
     daftar pilihan sesudah daftar termuat (putaran 265). */
  const optionsLoaded = options !== undefined && !optionsState?.isPending && !optionsState?.error;
  const splitterMissing = optionsLoaded && f.splitter_id !== "" && picked === undefined;
  /* Tempelan baru ke splitter berkapasitas belum diatur ditolak
     backend termasuk tanpa port (putaran 268); ONU yang sudah
     menempel di splitter itu dari sinkron perangkat tetap bisa
     disimpan untuk field tak terkait selama portnya tidak
     berubah, jadi penahan ini hanya untuk pindah splitter atau
     port terisi. */
  const savedSplitterId = str(current.splitter_id);
  const newAttach = f.splitter_id !== "" && f.splitter_id !== savedSplitterId;
  const capacityUnset = picked !== undefined && picked.ports === null
    && (f.splitter_port.trim() !== "" || newAttach);
  const zoneMissingWithSplitter = f.splitter_id !== "" && f.zone_id === "";

  const num = (v: string) => (v.trim() === "" ? null : Number(v));
  const text = (v: string) => (v.trim() === "" ? null : v.trim());
  const hasCoords = f.latitude.trim() !== "" && f.longitude.trim() !== "";
  // Koordinat tidak valid tidak boleh diam-diam jadi null saat submit: matikan Save
  // sampai diperbaiki. Sama untuk splitter port di bawah 1. Desimal
  // koma diterima ("-7,123456"), sama seperti drawer Splitter/Zone.
  const coordOk = decimalInRange;
  /* Kolom backend Numeric(9,6) membulatkan desimal berlebih
     diam-diam: batas 6 desimal dinyatakan di isian seperti
     Authorize dan drawer Zone/Splitter (putaran 273, catatan
     putaran 272). Nilai tersimpan dari kolom itu tidak pernah
     berlebih, jadi gerbang ini hanya menahan ketikan baru. */
  const coordPrecise = (v: string) => decimalPlaces(v) <= 6;
  // Pasangan wajib lengkap: latitude tanpa longitude (atau sebaliknya) bisa tersimpan
  // dan tautan peta tidak bisa dipakai — keduanya terisi atau keduanya kosong.
  const coordsValid = coordOk(f.latitude, -90, 90) && coordOk(f.longitude, -180, 180)
    && coordPrecise(f.latitude) && coordPrecise(f.longitude)
    && (f.latitude.trim() === "") === (f.longitude.trim() === "");
  const portValid = f.splitter_port.trim() === ""
    || (f.splitter_id !== "" && Number.isInteger(Number(f.splitter_port)) && Number(f.splitter_port) >= 1);
  // Alasan Simpan mati tampil di bawah isian penyebabnya, pola Field settings.
  const pairIncomplete = (f.latitude.trim() === "") !== (f.longitude.trim() === "");
  const latError = !coordOk(f.latitude, -90, 90)
    ? "Latitude must be a number from -90 to 90."
    : !coordPrecise(f.latitude) ? "Maximum 6 decimal places."
    : pairIncomplete && f.latitude.trim() === "" ? "Enter both Latitude and Longitude, or leave both empty." : undefined;
  const lonError = !coordOk(f.longitude, -180, 180)
    ? "Longitude must be a number from -180 to 180."
    : !coordPrecise(f.longitude) ? "Maximum 6 decimal places."
    : pairIncomplete && f.longitude.trim() === "" ? "Enter both Latitude and Longitude, or leave both empty." : undefined;
  const portError = !portValid
    ? (f.splitter_id === "" ? "Select a splitter first to enter a port." : "Splitter port must be an integer of 1 or greater.")
    : savedPortOverCapacity
      ? `Saved port ${f.splitter_port} is over this splitter's capacity (${portCount}); select a port within capacity first.`
      : capacityUnset
        ? (newAttach && f.splitter_port.trim() === ""
          ? "This splitter's capacity has not been set yet; set the splitter ratio first or select another splitter."
          : "This splitter's capacity has not been set yet; set the splitter ratio first or clear the port.")
        : undefined;
  const zoneError = zoneMissingWithSplitter
    ? "Select a zone: a splitter is attached, so the zone cannot be left empty."
    : undefined;
  const splitterError = splitterMissing
    ? "The saved splitter is no longer available. Select another splitter or remove it."
    : zoneMismatch
      ? `This splitter belongs to a different zone${pickedZoneName ? ` (${pickedZoneName})` : ""}, not the selected zone. Select that zone or another splitter.`
      : undefined;
  /* Karakter kontrol ditolak backend clean_optional_text
     untuk nama/alamat/kontak: alamat adalah textarea, jadi
     Enter atau tempelan multi-baris lama terkirim menjadi
     galat umum sesudah kirim (putaran 269, kelas yang sama
     dengan Authorize putaran 268). */
  const controlError = (v: string) => /[\u0000-\u001f\u007f]/.test(v)
    ? "Must not contain control characters or line breaks" : undefined;
  const nameError = controlError(f.customer_name);
  const addressError = controlError(f.address);
  const contactError = controlError(f.contact);
  const locationBlocked = portError !== undefined || zoneError !== undefined || splitterError !== undefined
    || nameError !== undefined || addressError !== undefined || contactError !== undefined;

  const locate = () => {
    if (geoBusy) return;
    if (!navigator.geolocation) {
      setGeoMsg("The browser does not support location.");
      return;
    }
    setGeoBusy(true);
    setGeoMsg("Getting location…");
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
      () => { setGeoMsg("Location could not be retrieved. Check the browser location permission."); setGeoBusy(false); },
      { enableHighAccuracy: true, timeout: 10_000 },
    );
  };

  const dirty = JSON.stringify(f) !== JSON.stringify({ zone_id: str(current.zone_id), splitter_id: str(current.splitter_id), splitter_port: str(current.splitter_port), customer_name: str(current.customer_name), address: str(current.address), contact: str(current.contact), latitude: str(current.latitude), longitude: str(current.longitude) });

  return (
    <ModalShell title="Update location details" icon={icon} action="Save" busy={busy} error={error} dirty={dirty} supported={supported}
                supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy}
                onClose={onClose} disabled={!dirty || !coordsValid || !portValid || locationBlocked}
                disabledReason={locationBlocked ? (portError ?? zoneError ?? splitterError ?? nameError ?? addressError ?? contactError) : undefined}
                onSubmit={() => onSubmit({
                  zone_id: num(f.zone_id), splitter_id: num(f.splitter_id),
                  splitter_port: num(f.splitter_port),
                  customer_name: text(f.customer_name), address: text(f.address),
                  contact: text(f.contact),
                  latitude: parseDecimal(f.latitude), longitude: parseDecimal(f.longitude),
                })}>
      {/* Selama pilihan dimuat select tetap setinggi field dan
          nilai tersimpan tetap tampil sebagai opsi cadangan:
          placeholder "Tanpa zone/splitter" lama terbaca seolah
          ONU tidak terikat apa pun (putaran 125). */}
      <Row label="Zone" error={zoneError}>
        {/* Satu nota bersama untuk select Zone dan Splitter
            (putaran 205, pola nota bersama F204-4). */}
        <Select value={f.zone_id} placeholder="No zone" label="Zone" autoFocus disabled={optionsState?.isPending}
                ariaDescribedBy={optionsState?.isPending || optionsState?.error ? "onu-location-note" : undefined}
                onChange={(v) => setF((p) => ({ ...p, zone_id: v, splitter_id: "", splitter_port: "" }))}>
          {f.zone_id !== "" && !(options?.zones ?? []).some((z) => String(z.id) === f.zone_id) && (
            <option value={f.zone_id}>{optionsState?.isPending ? `Loading zone (id ${f.zone_id})` : `Saved zone (id ${f.zone_id})`}</option>
          )}
          {(options?.zones ?? []).map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
        </Select>
        <FilterStateNote id="onu-location-note" loading={optionsState?.isPending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="Zone and splitter" />
      </Row>
      <Row label="Splitter" error={splitterError}>
        <Select value={f.splitter_id} placeholder="No splitter" label="Splitter" disabled={optionsState?.isPending}
                ariaDescribedBy={optionsState?.isPending || optionsState?.error ? "onu-location-note" : undefined}
                onChange={(v) => setF((p) => ({ ...p, splitter_id: v, splitter_port: "" }))}>
          {f.splitter_id !== "" && !splitters.some((s) => String(s.id) === f.splitter_id) && (
            <option value={f.splitter_id}>{optionsState?.isPending ? `Loading splitter (id ${f.splitter_id})` : `Saved splitter (id ${f.splitter_id})`}</option>
          )}
          {splitters.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </Select>
      </Row>
      <Row label="Splitter port" error={portError}
           hint={f.splitter_id === "" ? "Select a splitter first to enter a port."
             : picked !== undefined && picked.ports === null ? "This splitter's capacity has not been set yet; a port can be saved after the splitter ratio is set."
             : undefined}>
        {portCount > 0 ? (
          <Select value={f.splitter_port} placeholder="No port" label="Splitter port" mono
                  onChange={(v) => set("splitter_port", v)}>
            {savedPortOverCapacity && (
              <option value={f.splitter_port} disabled>Saved port {f.splitter_port} (over capacity {portCount})</option>
            )}
            {Array.from({ length: portCount }, (_, i) => (
              <option key={i + 1} value={i + 1}>{i + 1}</option>
            ))}
          </Select>
        ) : (
          <input className={monoField} type="number" min={1} inputMode="numeric" value={f.splitter_port}
                 disabled={f.splitter_id === ""}
                 placeholder={f.splitter_id === "" ? "Select a splitter first…" : "Example: 3"}
                 aria-label="Splitter port" onChange={(e) => set("splitter_port", e.target.value)} />
        )}
      </Row>
      {/* Batas karakter sama dengan skema backend (nama 255, alamat
          500, kontak 100) supaya isian kepanjangan tertangkap di sini,
          bukan sebagai galat umum sesudah terkirim. */}
      <Row label="Customer Name" error={nameError}>
        <input className={field} value={f.customer_name} aria-label="Customer Name" maxLength={255} placeholder="Example: Andi Saputra"
               onChange={(e) => set("customer_name", e.target.value)} />
      </Row>
      <Row label="Address or comment" error={addressError}>
        {/* Alamat panjang tidak muat terbaca di isian satu baris:
            textarea tiga baris, kelas field tanpa tinggi tetap
            (putaran 253). */}
        <textarea className="w-full min-w-0 rounded-md border border-strong bg-surface px-3.5 py-2.5 text-sm text-primary" rows={3}
                  value={f.address} aria-label="Address or comment" maxLength={500} placeholder="Example: Dusun Krajan, RT 02/RW 03"
                  onChange={(e) => set("address", e.target.value)} />
      </Row>
      {/* Kontak inputMode tel seperti Kontak Authorize (putaran
          152): papan ketik ponsel membuka pad telepon untuk
          nomor HP/WA; pola Authorize tidak memakai spellCheck
          di isian ini. */}
      <Row label="Contact" error={contactError}>
        <input className={field} value={f.contact} aria-label="Contact" maxLength={100}
               autoComplete="off" inputMode="tel" placeholder="Example: 0812-3456-7890"
               onChange={(e) => set("contact", e.target.value)} />
      </Row>
      {/* Lintang dan Bujur sepasang: dua kolom mulai sm seperti drawer
          Zone dan Splitter, satu kolom di layar sempit. */}
      <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
        <Row label="Latitude" error={latError}>
          <input className={monoField} value={f.latitude} inputMode="decimal" placeholder="Example: -7.810000" aria-label="Latitude"
                 onChange={(e) => set("latitude", e.target.value)} />
        </Row>
        <Row label="Longitude" error={lonError}>
          <input className={monoField} value={f.longitude} inputMode="decimal" placeholder="Example: 110.920000" aria-label="Longitude"
                 onChange={(e) => set("longitude", e.target.value)} />
        </Row>
      </div>
      {/* Tombol lokasi + tautan peta sebaris di bawah Bujur, sejajar tepi
          kiri isian (label Row kini di atas isian, bukan kolom samping).
          Tautan peta bertransisi token gerak (putaran 193) setoken
          tautan brand Detail ONU lain. */}
      {/* gap-x-3 gap-y-2 setoken pasangan teks + tombol banner
          (putaran 232-233): tautan peta dan pesan lokasi yang
          turun baris di modal sempit berjarak 8px dari tombolnya,
          bukan 12px gap-3 rata lama. */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <Button size="md" busy={geoBusy} onClick={locate}>Get current location</Button>
        {hasCoords && coordsValid && (
          <a className="inline-flex min-h-11 items-center px-1 text-sm text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98]" target="_blank" rel="noreferrer"
             href={`https://www.openstreetmap.org/?mlat=${parseDecimal(f.latitude)}&mlon=${parseDecimal(f.longitude)}#map=17/${parseDecimal(f.latitude)}/${parseDecimal(f.longitude)}`}>
            Open in Map
            {/* Tab baru dinyatakan ke pembaca layar (putaran 199,
                pola tautan IP dan lokasi Detail ONU). */}
            <span className="sr-only">(new tab)</span>
          </a>
        )}
        {geoMsg && <span className="text-xs text-muted" role={geoBusy ? "status" : "alert"}>{geoMsg}</span>}
      </div>
    </ModalShell>
  );
}
