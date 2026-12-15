/** Modal satu/dua field: Change ONU type, Update ONU external ID, Configure speed profiles,
 *  Replace ONU by SN. Semuanya memakai `ModalShell` yang sama. */
import { useState } from "react";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import type { OnuConfigOptions } from "../../../lib/onuActions";
import { FilterStateNote, monoMutedText } from "../../crud";
import { NoticeBanner, onuTypeNameOf, profileLabel, speedProfileNameOf, kindIs } from "../../data";
import { ModalShell, Row, Select, monoField, type OptionsState, type SupportErrProps } from "./ModalShell";
import { withinCodePoints } from "../../../lib/formSchemas";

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
  /* Baseline dibekukan saat modal dibuka (putaran 283). */
  const [baseCurrent] = useState(() => current);
  const [id, setId] = useState(baseCurrent === null ? "" : String(baseCurrent));
  // Tipe nonaktif tidak ada di opsi (backend memfilter is_active): nilai awal seperti
  // itu tidak boleh bisa dikirim ulang — Save mati sampai tipe aktif dipilih.
  // Selama pilihan dimuat, ketiadaan di daftar bukan bukti stale:
  // galat "tidak aktif lagi" lama tampil palsu (putaran 125).
  const pending = optionsState?.isPending ?? false;
  const idInList = (options?.onu_types ?? []).some((t) => String(t.id) === id);
  /* Daftar tipe config-options terplafon MASTER_LIST_MAX
     (backend putaran 296): tipe di luar baris termuat belum
     tentu nonaktif, jadi vonis nonaktif hanya dari daftar
     utuh dan keadaan terpotong menahan dengan sebab belum
     terverifikasi (putaran 303, pola profil TR-069
     putaran 299). */
  const typesTruncated = options?.onu_types_truncated === true;
  /* Muatan pilihan gagal juga bukan bukti tipe nonaktif:
     vonis hilang hanya dari daftar termuat tanpa galat,
     pola optionsLoaded modal Lokasi; galat menahan sebagai
     belum terverifikasi (putaran 313). */
  const optionsLoaded = options !== undefined && !pending && !optionsState?.error;
  const idMissing = optionsLoaded && !typesTruncated && id !== "" && !idInList;
  const idUnverified = !pending && id !== "" && !idInList && !idMissing;
  const idUnverifiedReason = typesTruncated
    ? "The ONU type list is incomplete, so the saved type could not be verified yet. Select a loaded type."
    : "The ONU type options could not be verified yet. Try again to reload them.";
  const unchanged = id === (baseCurrent === null ? "" : String(baseCurrent));
  /* Konflik suntingan bersamaan (putaran 291, pola SpeedProfile
     putaran 289): tipe tersimpan berubah di server sejak modal
     dibuka dan pilihan operator berbeda dari nilai baru itu. */
  const conflict = !unchanged && current !== baseCurrent && String(current ?? "") !== id;
  return (
    <ModalShell title="Update ONU type" action="Save" {...c} dirty={!unchanged} disabled={unchanged || id === "" || !idInList || pending}
                /* Sebab kaki hanya yang belum tampil (putaran 591,
                   pola drawer putaran 590): memuat tampil sebagai
                   nota isian dan tipe hilang atau belum
                   terverifikasi sebagai galat isiannya; yang
                   tinggal di kaki hanya belum memilih tipe pada
                   ONU tanpa tipe tersimpan, yang galat isiannya
                   memang tidak tampil. Penahan Save tetap penuh. */
                disabledReason={id === "" && baseCurrent === null ? "Select an ONU type first." : undefined}
                onSubmit={() => id !== "" && idInList && onSubmit({ onu_type_id: Number(id) })}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <Row label="ONU type" error={
        idMissing ? "The saved type is no longer active. Select an active type."
        : idUnverified ? idUnverifiedReason
        : id === "" && baseCurrent !== null ? "Select an ONU type." : undefined
      }>
        {/* Nota keadaan pilihan terhubung ke select-nya
            (putaran 205, pola F204-4). */}
        <Select value={id} onChange={setId} placeholder="Select a type…" label="ONU type" autoFocus disabled={pending}
                ariaDescribedBy={pending || optionsState?.error || typesTruncated ? "onu-type-note" : undefined}>
          {id !== "" && !idInList && <option value={id}>Saved type (id {id}){idMissing ? " (no longer active)" : idUnverified ? " (not verified yet)" : ""}</option>}
          {(options?.onu_types ?? []).map((t) => <option key={t.id} value={t.id}>{onuTypeNameOf(t)}</option>)}
        </Select>
        <FilterStateNote id="onu-type-note" loading={pending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="ONU type" truncated={typesTruncated} />
      </Row>
    </ModalShell>
  );
}

export function ExternalIdModal(
  { current, onSubmit, ...c }:
  Common & { current: string | null; onSubmit: (body: { external_id: string | null }) => void },
) {
  const [baseCurrent] = useState(() => current);
  const [v, setV] = useState(baseCurrent ?? "");
  // Backend max_length 50 dinilai sebagai galat isian:
  // maxLength di input lama memotong tempelan panjang
  // diam-diam tanpa sebab terlihat (putaran 273).
  // Bandingkan sesudah trim: spasi saja bukan perubahan (nilai efektifnya null),
  // jadi Simpan tidak aktif untuk penghapusan yang sebenarnya tidak mengubah apa pun.
  const effective = v.trim() === "" ? null : v.trim();
  const unchanged = effective === baseCurrent;
  /* Karakter kontrol dinilai pada body terkirim ter-trim
     (putaran 283): tab tepi menghasilkan body bersih yang
     diterima backend. */
  const controlBad = /[\u0000-\u001f\u007f]/.test(v.trim());
  /* Dinilai per code point pada nilai terkirim (ter-trim)
     seperti max_length pydantic (putaran 283): .length
     UTF-16 menolak ID eksternal astral sah di separuh
     batasnya. */
  const lengthBad = !withinCodePoints(50)(v.trim());
  /* Konflik suntingan bersamaan (putaran 291): ID eksternal
     tersimpan berubah di server sejak modal dibuka dan nilai
     efektif operator berbeda dari nilai baru itu. */
  const conflict = !unchanged && current !== baseCurrent && effective !== current;
  return (
    <ModalShell title="Update ONU external ID" action="Save" {...c} dirty={!unchanged}
                disabled={unchanged || lengthBad || controlBad}
                /* Panjang dan karakter kontrol sudah tampil
                   sebagai galat isian di bawah, jadi kaki tidak
                   mengulangnya (putaran 591); penahan Save tetap
                   rantai penuh. */
                onSubmit={() => onSubmit({ external_id: effective })}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <Row label="ONU external ID" error={lengthBad ? "External ID must be at most 50 characters." : controlBad ? "Must not contain control characters or line breaks" : undefined}
           hint={baseCurrent ? "Maximum 50 characters. Leave empty to remove it." : "Maximum 50 characters."}>
        <input className={monoField} value={v} spellCheck={false} autoComplete="off" autoCapitalize="none" autoCorrect="off" aria-label="ONU external ID" autoFocus={shouldAutoFocus()}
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
  /* Baseline per arah dibekukan (putaran 283). */
  const [baseCurrent] = useState(() => current);
  const [baseName] = useState(() => currentName);
  const [dn, setDn] = useState(baseCurrent.download === null ? "" : String(baseCurrent.download));
  const [up, setUp] = useState(baseCurrent.upload === null ? "" : String(baseCurrent.upload));
  const list = options?.speed_profiles ?? [];
  /* Worker menolak profil berarah salah dan profil belum
     ter-push; daftar per arah hanya memuat arahnya persis
     (putaran 273). */
  const byDir = (dir: string) =>
    list.filter((p) => kindIs(p.direction, dir));
  // Profil aplikasi yang belum ada di OLT dibuatkan di OLT oleh
  // worker saat apply (perintah pemilik 2026-12-12): pilihannya
  // tetap bisa dipilih dan ditandai akan dibuat.
  const profileOption = (p: (typeof list)[number], _currentValue: string) => {
    const unpushed = p.pushed === false;
    return (
      <option key={p.id} value={p.id}>
        {profileLabel(speedProfileNameOf(p), p.speed_kbps)}{unpushed ? " (will be created on the OLT)" : ""}
      </option>
    );
  };
  // Nilai lama yang tidak ada di daftar (mis. profil nonaktif) tetap ditampilkan
  // sebagai info, supaya select tidak kosong padahal state masih menyimpan nilai itu
  // — tetapi TIDAK boleh dikirim ulang: Save mati selama arah yang terpilih adalah
  // nilai fallback di luar daftar aktif.
  // Selama pilihan dimuat daftar kosong bukan bukti profil
  // stale (putaran 125).
  const pending = optionsState?.isPending ?? false;
  /* Muatan pilihan gagal juga bukan bukti profil tidak bisa
     diterapkan: label cadangan dan vonis hilang hanya dari
     daftar termuat tanpa galat (putaran 313). */
  const optionsLoaded = options !== undefined && !pending && !optionsState?.error;
  /* Daftar profil config-options kini berplafon MASTER_LIST_MAX
     berpenanda speed_profiles_truncated (backend putaran 322):
     profil tersimpan di luar baris termuat daftar terpotong
     belum terverifikasi, bukan vonis tidak aktif (pola
     optionsComplete modal Eth/Wifi putaran 321). */
  const profilesTruncated = options?.speed_profiles_truncated === true;
  const optionsComplete = optionsLoaded && !profilesTruncated;
  const fallback = (value: string, dir: string, name: string | null | undefined) => {
    if (value === "" || byDir(dir).some((p) => String(p.id) === value)) return null;
    const found = list.find((p) => String(p.id) === value);
    const label = found ? profileLabel(speedProfileNameOf(found), found.speed_kbps) : name ?? `Profile ${value}`;
    return <option key={value} value={value} disabled>{label} {optionsComplete ? "(saved, cannot be applied)" : "(saved, not verified yet)"}</option>;
  };
  /* Nilai terpilih dinilai per arah: tidak ada di daftar
     aktif, berarah salah, atau belum ter-push semuanya
     pasti ditolak worker (putaran 273). */
  const profileError = (value: string, dir: string): string | undefined => {
    if (pending || value === "") return undefined;
    const found = list.find((p) => String(p.id) === value);
    if (!found) return optionsComplete
      ? "The saved profile is no longer active. Select an active profile."
      : profilesTruncated && optionsLoaded
        ? "The speed profile list is incomplete, so the saved profile could not be verified yet. Select a loaded profile."
        : "The saved profile could not be verified yet. Try again to reload the speed profile options.";
    if (!kindIs(found.direction, dir)) return `The saved profile is not a ${dir} profile. Select a ${dir} profile.`;
    if (found.pushed === false) return "The saved profile has not been pushed to the OLT yet. Select a pushed profile.";
    return undefined;
  };
  /* Berubah dinilai per arah: backend melewatkan arah
     bernilai null, jadi arah tersimpan yang basi tidak
     mengunci perubahan arah lain, dan memilih "Leave
     unchanged" bukan perubahan yang mengantre job
     penerapan ulang. Galat basi hanya untuk arah yang
     berubah (putaran 281). */
  const dnChanged = dn !== "" && dn !== (baseCurrent.download === null ? "" : String(baseCurrent.download));
  const upChanged = up !== "" && up !== (baseCurrent.upload === null ? "" : String(baseCurrent.upload));
  const dnError = dnChanged ? profileError(dn, "download") : undefined;
  const upError = upChanged ? profileError(up, "upload") : undefined;
  const dirty = dnChanged || upChanged;
  /* Konflik suntingan bersamaan (putaran 289). */
  const conflict = (dnChanged && current.download !== baseCurrent.download && String(current.download ?? "") !== dn)
    || (upChanged && current.upload !== baseCurrent.upload && String(current.upload ?? "") !== up);
  return (
    <ModalShell title="Configure speed profiles" action="Save" {...c} dirty={dirty}
                disabled={!dirty || dnError !== undefined || upError !== undefined || pending}
                /* Sebab kaki hanya yang belum tampil (putaran 591):
                   memuat tampil sebagai nota isian Download dan
                   galat profil per arah sebagai galat isian
                   Download atau Upload, jadi kaki tinggal
                   cadangan ModalShell keadaan belum berubah.
                   Penahan Save tetap rantai penuh. */
                onSubmit={() => onSubmit({
                  download_profile: dnChanged ? Number(dn) : null,
                  upload_profile: upChanged ? Number(up) : null,
                })}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <Row label="Download Profile" error={dnError}>
        {/* Satu nota bersama untuk kedua select profil
            (putaran 205, pola nota bersama F204-4). */}
        <Select value={dn} onChange={setDn} autoFocus disabled={pending}
                placeholder={baseCurrent.download === null ? "Select a profile…" : "Leave unchanged"}
                label="Download Profile"
                ariaDescribedBy={pending || optionsState?.error || profilesTruncated ? "onu-speed-note" : undefined}>
          {fallback(dn, "download", baseName?.download)}
          {byDir("download").map((p) => profileOption(p, dn))}
        </Select>
        <FilterStateNote id="onu-speed-note" loading={pending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="Speed profiles" truncated={profilesTruncated} />
      </Row>
      <Row label="Upload Profile" error={upError}>
        <Select value={up} onChange={setUp} disabled={pending}
                placeholder={baseCurrent.upload === null ? "Select a profile…" : "Leave unchanged"}
                label="Upload Profile"
                ariaDescribedBy={pending || optionsState?.error || profilesTruncated ? "onu-speed-note" : undefined}>
          {fallback(up, "upload", baseName?.upload)}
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
  /* Serial Number saat modal dibuka dibekukan (putaran 291):
     baris "Current Serial Number" di bawah mengikuti nilai
     hidup, jadi penggantian oleh operator lain selagi modal
     terbuka dinyatakan, bukan diam-diam mengganti perangkat
     yang kini terpasang. */
  const [baseSn] = useState(() => currentSn);
  const snChanged = currentSn !== baseSn;
  // Galat format tampil sesudah isian ditinggalkan (blur): ketikan
  // sebagian lama langsung bertanda galat di tengah mengetik
  // (putaran 253). Alasan Replace mati tetap disebut.
  const [snTouched, setSnTouched] = useState(false);
  // Samakan dengan backend: ^[A-Z0-9]{8,20}$ setelah upper (bukan sekadar >= 4).
  const ok = !snChanged && /^[A-Z0-9]{8,20}$/.test(sn) && sn !== currentSn.toUpperCase();
  return (
    <ModalShell title="Replace ONU by Serial Number" action="Replace" {...c} dirty={sn !== ""} disabled={!ok}
                /* Sebab kaki hanya yang belum tampil (putaran 591):
                   serial berubah sudah banner, dan galat format
                   sesudah isian ditinggalkan sudah galat isian;
                   yang tinggal di kaki isian kosong dan galat
                   format yang galat isiannya belum tampil.
                   Penahan Replace tetap !ok penuh. */
                disabledReason={sn === "" ? "Enter the new Serial Number first."
                  : !ok && !snChanged && !snTouched ? sn === currentSn.toUpperCase()
                    ? "The new Serial Number is the same as the current Serial Number."
                    : "Serial Number must be 8 to 20 uppercase letters or digits."
                  : undefined}
                onSubmit={() => ok && onSubmit({ new_sn: sn })}>
      {snChanged && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          The Serial Number changed on the server while this dialog was open. The current Serial Number below is the latest one; close and reopen this dialog to review the current device before replacing it.
        </NoticeBanner>
      )}
      <Row label="Current Serial Number">
        <span className={monoMutedText}>{currentSn}</span>
      </Row>
      {/* Galat lewat prop error Row: Row memasang aria-invalid dan
          aria-describedby ke input; span kustom lama memutus hubungan
          itu karena anak Row bukan lagi satu kontrol. */}
      <Row label="New Serial Number" error={snTouched && sn !== "" && !ok && !snChanged
        ? sn === currentSn.toUpperCase()
          ? "The new Serial Number is the same as the current Serial Number."
          : "Serial Number must be 8 to 20 uppercase letters or digits."
        : undefined}>
        <input className={monoField} value={sn} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" aria-label="New Serial Number" autoFocus={shouldAutoFocus()}
               placeholder="Example: ZTEGC0000001" onBlur={() => setSnTouched(true)}
               onChange={(e) => setSn(e.target.value.trim().toUpperCase())} />
      </Row>
    </ModalShell>
  );
}
