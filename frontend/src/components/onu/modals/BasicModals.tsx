/** Modal satu/dua field: Change ONU type, Update ONU external ID, Configure speed profiles,
 *  Replace ONU by SN. Semuanya memakai `ModalShell` yang sama. */
import { useState } from "react";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import type { OnuConfigOptions } from "../../../lib/onuActions";
import { FilterStateNote, monoMutedText } from "../../crud";
import { profileLabel } from "../../data";
import { ModalShell, Row, Select, monoField, type OptionsState, type SupportErrProps } from "./ModalShell";

type Common = SupportErrProps & {
  supported: boolean | null;
  note?: string | null;
  busy?: boolean;
  error?: string | null;
  onClose: () => void;
  optionsState?: OptionsState;
};

export function OnuTypeModal(
  { options, optionsState, current, onSubmit, ...c }:
  Common & {
    options: OnuConfigOptions | undefined;
    current: number | null;
    onSubmit: (body: { onu_type_id: number }) => void;
  },
) {
  const [id, setId] = useState(current === null ? "" : String(current));
  // Tipe nonaktif tidak ada di opsi (backend memfilter is_active): nilai awal seperti
  // itu tidak boleh bisa dikirim ulang — Save mati sampai tipe aktif dipilih.
  // Selama pilihan dimuat, ketiadaan di daftar bukan bukti stale:
  // galat "tidak aktif lagi" lama tampil palsu (putaran 125).
  const pending = optionsState?.isPending ?? false;
  const idInList = (options?.onu_types ?? []).some((t) => String(t.id) === id);
  const unchanged = id === (current === null ? "" : String(current));
  return (
    <ModalShell title="Update ONU type" action="Save" {...c} dirty={!unchanged} disabled={unchanged || id === "" || !idInList || pending}
                disabledReason={pending ? "Loading ONU type options…" : id === "" ? "Select an ONU type first." : undefined}
                onSubmit={() => id !== "" && idInList && onSubmit({ onu_type_id: Number(id) })}>
      <Row label="ONU type" error={
        !pending && id !== "" && !idInList ? "The saved type is no longer active. Select an active type."
        : id === "" && current !== null ? "Select an ONU type." : undefined
      }>
        {/* Nota keadaan pilihan terhubung ke select-nya
            (putaran 205, pola F204-4). */}
        <Select value={id} onChange={setId} placeholder="Select a type…" label="ONU type" autoFocus disabled={pending}
                ariaDescribedBy={pending || optionsState?.error ? "onu-type-note" : undefined}>
          {id !== "" && !idInList && <option value={id}>Saved type (id {id})</option>}
          {(options?.onu_types ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </Select>
        <FilterStateNote id="onu-type-note" loading={pending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="ONU type" />
      </Row>
    </ModalShell>
  );
}

export function ExternalIdModal(
  { current, onSubmit, ...c }:
  Common & { current: string | null; onSubmit: (body: { external_id: string | null }) => void },
) {
  const [v, setV] = useState(current ?? "");
  // Backend max_length 50 dinilai sebagai galat isian:
  // maxLength di input lama memotong tempelan panjang
  // diam-diam tanpa sebab terlihat (putaran 273).
  // Bandingkan sesudah trim: spasi saja bukan perubahan (nilai efektifnya null),
  // jadi Simpan tidak aktif untuk penghapusan yang sebenarnya tidak mengubah apa pun.
  const effective = v.trim() === "" ? null : v.trim();
  const unchanged = effective === current;
  /* Karakter kontrol ditolak backend clean_optional_text
     pada jalur external-id: tempelan ber-tab/kontrol lama
     terkirim menjadi galat umum sesudah kirim
     (putaran 269). */
  const controlBad = /[\u0000-\u001f\u007f]/.test(v);
  const lengthBad = v.trim().length > 50;
  return (
    <ModalShell title="Update ONU external ID" action="Save" {...c} dirty={!unchanged}
                disabled={unchanged || lengthBad || controlBad}
                disabledReason={lengthBad ? "External ID must be at most 50 characters." : controlBad ? "External ID must not contain control characters." : undefined}
                onSubmit={() => onSubmit({ external_id: effective })}>
      <Row label="ONU external ID" error={lengthBad ? "External ID must be at most 50 characters." : controlBad ? "Must not contain control characters or line breaks" : undefined}
           hint={current ? "Maximum 50 characters. Leave empty to remove it." : "Maximum 50 characters."}>
        <input className={monoField} value={v} spellCheck={false} autoComplete="off" aria-label="ONU external ID" autoFocus={shouldAutoFocus()}
               onChange={(e) => setV(e.target.value)} />
      </Row>
    </ModalShell>
  );
}

export function SpeedProfileModal(
  { options, optionsState, current, currentName, onSubmit, ...c }:
  Common & {
    options: OnuConfigOptions | undefined;
    current: { download: number | null; upload: number | null };
    /** Nama profil saat ini, hanya untuk menampilkan nilai lama yang tidak ada di daftar aktif. */
    currentName?: { download: string | null; upload: string | null };
    onSubmit: (body: { upload_profile: number | null; download_profile: number | null }) => void;
  },
) {
  const [dn, setDn] = useState(current.download === null ? "" : String(current.download));
  const [up, setUp] = useState(current.upload === null ? "" : String(current.upload));
  const list = options?.speed_profiles ?? [];
  /* Worker menolak profil berarah salah dan profil belum
     ter-push; daftar per arah hanya memuat arahnya persis
     (putaran 273). */
  const byDir = (dir: string) =>
    list.filter((p) => p.direction === dir);
  // Profil aktif yang belum di-push ke OLT ditolak semua jalur apply
  // backend (tidak ada device_profile_id): pilihannya mati
  // tanpa pengecualian nilai tersimpan, karena mengirim
  // ulang profil tersimpan yang belum ter-push juga pasti
  // ditolak; opsi cadangan per arah menampilkannya apa
  // adanya (putaran 273).
  const profileOption = (p: (typeof list)[number], _currentValue: string) => {
    const unpushed = p.pushed === false;
    return (
      <option key={p.id} value={p.id} disabled={unpushed}>
        {profileLabel(p.name, p.speed_kbps)}{unpushed ? " (not yet pushed to the OLT)" : ""}
      </option>
    );
  };
  // Nilai lama yang tidak ada di daftar (mis. profil nonaktif) tetap ditampilkan
  // sebagai info, supaya select tidak kosong padahal state masih menyimpan nilai itu
  // — tetapi TIDAK boleh dikirim ulang: Save mati selama arah yang terpilih adalah
  // nilai fallback di luar daftar aktif.
  const fallback = (value: string, dir: string, name: string | null | undefined) => {
    if (value === "" || byDir(dir).some((p) => String(p.id) === value)) return null;
    const found = list.find((p) => String(p.id) === value);
    const label = found ? profileLabel(found.name, found.speed_kbps) : name ?? `Profile ${value}`;
    return <option key={value} value={value} disabled>{label} (saved, cannot be applied)</option>;
  };
  // Selama pilihan dimuat daftar kosong bukan bukti profil
  // stale (putaran 125).
  const pending = optionsState?.isPending ?? false;
  /* Nilai terpilih dinilai per arah: tidak ada di daftar
     aktif, berarah salah, atau belum ter-push semuanya
     pasti ditolak worker (putaran 273). */
  const profileError = (value: string, dir: string): string | undefined => {
    if (pending || value === "") return undefined;
    const found = list.find((p) => String(p.id) === value);
    if (!found) return "The saved profile is no longer active. Select an active profile.";
    if (found.direction !== dir) return `The saved profile is not a ${dir} profile. Select a ${dir} profile.`;
    if (found.pushed === false) return "The saved profile has not been pushed to the OLT yet. Select a pushed profile.";
    return undefined;
  };
  const dnError = profileError(dn, "download");
  const upError = profileError(up, "upload");
  const dnStale = dnError !== undefined;
  const upStale = upError !== undefined;
  // Placeholder kosong = lewati arah itu (backend hanya mengubah arah yang terisi),
  // jadi labelnya mengikuti ada tidaknya nilai awal: "Jangan ubah" bila sudah ada,
  // "Pilih profil…" bila memang masih kosong. Save mati bila kedua arah kosong,
  // sama seperti validasi backend "Pilih minimal satu profile".
  const unchanged = dn === (current.download === null ? "" : String(current.download))
    && up === (current.upload === null ? "" : String(current.upload));
  return (
    <ModalShell title="Configure speed profiles" action="Save" {...c} dirty={!unchanged}
                disabled={unchanged || (dn === "" && up === "") || dnStale || upStale || pending}
                disabledReason={pending ? "Loading speed profile options…" : dnError ?? upError ?? (dn === "" && up === "" ? "Select at least one profile first." : undefined)}
                onSubmit={() => onSubmit({
                  download_profile: dn === "" ? null : Number(dn),
                  upload_profile: up === "" ? null : Number(up),
                })}>
      <Row label="Download Profile" error={dnError}>
        {/* Satu nota bersama untuk kedua select profil
            (putaran 205, pola nota bersama F204-4). */}
        <Select value={dn} onChange={setDn} autoFocus disabled={pending}
                placeholder={current.download === null ? "Select a profile…" : "Leave unchanged"}
                label="Download Profile"
                ariaDescribedBy={pending || optionsState?.error ? "onu-speed-note" : undefined}>
          {fallback(dn, "download", currentName?.download)}
          {byDir("download").map((p) => profileOption(p, dn))}
        </Select>
        <FilterStateNote id="onu-speed-note" loading={pending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="Speed profiles" />
      </Row>
      <Row label="Upload Profile" error={upError ?? (dn === "" && up === "" && !unchanged ? "Select at least one profile to change." : undefined)}>
        <Select value={up} onChange={setUp} disabled={pending}
                placeholder={current.upload === null ? "Select a profile…" : "Leave unchanged"}
                label="Upload Profile"
                ariaDescribedBy={pending || optionsState?.error ? "onu-speed-note" : undefined}>
          {fallback(up, "upload", currentName?.upload)}
          {byDir("upload").map((p) => profileOption(p, up))}
        </Select>
      </Row>
    </ModalShell>
  );
}

export function ReplaceSnModal(
  { currentSn, onSubmit, ...c }:
  Common & { currentSn: string; onSubmit: (body: { new_sn: string }) => void },
) {
  const [sn, setSn] = useState("");
  // Galat format tampil sesudah isian ditinggalkan (blur): ketikan
  // sebagian lama langsung bertanda galat di tengah mengetik
  // (putaran 253). Alasan Replace mati tetap disebut.
  const [snTouched, setSnTouched] = useState(false);
  // Samakan dengan backend: ^[A-Z0-9]{8,20}$ setelah upper (bukan sekadar >= 4).
  const ok = /^[A-Z0-9]{8,20}$/.test(sn) && sn !== currentSn.toUpperCase();
  return (
    <ModalShell title="Replace ONU by Serial Number" action="Replace" {...c} dirty={sn !== ""} disabled={!ok}
                disabledReason={sn === "" ? "Enter the new Serial Number first."
                  : !ok ? sn === currentSn.toUpperCase()
                    ? "The new Serial Number is the same as the current Serial Number."
                    : "Serial Number must be 8 to 20 uppercase letters or digits."
                  : undefined}
                onSubmit={() => ok && onSubmit({ new_sn: sn })}>
      <Row label="Current Serial Number">
        <span className={monoMutedText}>{currentSn}</span>
      </Row>
      {/* Galat lewat prop error Row: Row memasang aria-invalid dan
          aria-describedby ke input; span kustom lama memutus hubungan
          itu karena anak Row bukan lagi satu kontrol. */}
      <Row label="New Serial Number" error={snTouched && sn !== "" && !ok
        ? sn === currentSn.toUpperCase()
          ? "The new Serial Number is the same as the current Serial Number."
          : "Serial Number must be 8 to 20 uppercase letters or digits."
        : undefined}>
        <input className={monoField} value={sn} autoComplete="off" spellCheck={false} aria-label="New Serial Number" autoFocus={shouldAutoFocus()}
               placeholder="Example: ZTEGC0000001" onBlur={() => setSnTouched(true)}
               onChange={(e) => setSn(e.target.value.trim().toUpperCase())} />
      </Row>
    </ModalShell>
  );
}
