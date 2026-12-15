"""Kelengkapan data setelah OLT baru terhubung: isi kolom ONU yang masih kosong dari
isi NYATA device, tanpa input manual.

BUG NYATA (OLT WNG, C320, 246 ONU, 2026-10-25): `sync_olt_metrics` sukses membaca 246
`name` + 246 `description` ke DB, tapi SEMUA kolom turunannya tetap kosong —
`zone_id` 0/246, `splitter_id` 0/246, `address` 0/246, `download_speed_profile_id` 0/246,
`upload_speed_profile_id` 0/246, `vlan_id` 0/246, `distance_m` 0/246. Sebabnya dua:
  1. `onu_device_metadata.parse_device_description()` sudah benar tapi TIDAK PERNAH
     DIPANGGIL dari mana pun (grep kosong) — jadi zone/alamat/ODP/tanggal otorisasi
     tidak pernah diurai dari `description` yang sudah ada di DB;
  2. speed profile + VLAN per-ONU memang belum punya langkah sinkron sama sekali
     (`fetch_inventory` tidak membacanya). Sekarang dibaca lewat SNMP
     (`driver.fetch_provisioning()`, 7 bulkwalk untuk seluruh OLT) — bukan sesi CLI,
     sesuai preferensi terkunci user.

Idempoten: aman dipanggil berulang. Nilai yang SUDAH terisi tidak pernah ditimpa, jadi
isian manual operator menang (kecuali `distance_m`, murni telemetri device).

Izin pembuatan master data: untuk Zone dan Splitter/ODP, nama yang ditemukan di
`description` dibuat sebagai baris master baru bila belum ada. Pemilik memberi
izin eksplisit 2026-12-02 ("setiap ada odp baru atau ada pelanggan dengan
odb_xxxx maka akan otomatis membuat odp baru di aplikasinya", berlaku juga
zone, tipe ONU, speed profile, dan master lain): pemanggil berkala mengirim
`create_master=True`. `create_master=False` tersisa untuk pemanggil yang hanya
boleh memasangkan ke master yang sudah ada.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DriverError
from app.core.serial import serial_verdict
from app.core.signal import SYNC_STAMP_MAX_AGE, sync_stamp_stale
from app.drivers.base import OltDriver
from app.drivers.errors import redacted_error_text
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import olt_repo
from app.services import master_data_service, speed_profile_service
from app.services.onu_device_metadata import parse_device_description

#: config_state baris niat operator yang belum terbukti teraplikasi
#: (item 4 antrean test ONU, putaran 380): authorize yang gagal
#: meninggalkan pilihan operator di baris (VLAN internet, profil
#: speed, zone, splitter, external_id) sementara perangkat belum
#: punya templatnya. Cermin sinkron tidak boleh menghapus pilihan
#: itu dari bukti ketiadaan perangkat, dan nilai positif perangkat
#: pun dilewati supaya niat operator menang utuh sampai resync
#: membuktikan templatnya dan baris menjadi success. Telemetri
#: murni perangkat (service_vlan_ids, distance_m) tetap diperbarui
#: jujur. config_state kosong (fake tes lama; kolom DB non-null dan
#: sync_onu_metadata memuatnya) berperilaku cermin lama.
_OPERATOR_INTENT_STATES = ("failed", "initial", "configuring")


def _operator_intent_row(onu) -> bool:
    return getattr(onu, "config_state", None) in _OPERATOR_INTENT_STATES


async def sync_onu_metadata(db: AsyncSession, olt: Olt, driver: OltDriver,
                            *, create_master: bool = True,
                            description_changed_ids: set[int] | None = None,
                            provisioning_exclude_positions: set[tuple[int, int, int]] | None = None,
                            prefetched_provisioning=None,
                            claim=None) -> dict:
    """Lengkapi metadata + provisioning semua ONU satu OLT. Commit diserahkan pemanggil.

    Kontrak untuk rantai onboarding: dijalankan SETELAH inventory ONU masuk DB
    (`sync_olt_metrics`), karena bekerja dari kolom `onus.description` yang sudah terisi.

    `description_changed_ids` = ONU yang description device-nya berubah pada
    adopsi siklus ini (perubahan luar, mis. CLI langsung): turunan
    zone/splitter/alamat/kontak/ID eksternalnya dihitung ulang penuh dari
    description baru, termasuk memindahkan atau melepas tautan. ONU lain
    tetap perilaku lama: hanya mengisi kolom yang masih kosong, jadi edit
    aplikasi bertahan selama device tidak berubah.
    """
    now = datetime.now(UTC)
    # Provisioning diambil DULU sebagai penanda gagal: kegagalan SNMP
    # sesudah turunan deskripsi menulis akan me-rollback relink
    # zone/splitter, padahal baseline deskripsi sudah ter-commit fase
    # inventaris sehingga siklus berikutnya tidak melihat perubahan
    # lagi dan relink hilang permanen. Dengan urutan ini turunan
    # deskripsi selalu jalan dan ter-commit pemanggil; provisioning
    # yang gagal menjadi hasil parsial jujur.
    # Fetch-nya mendahului muatan armada (putaran 273 E, pola
    # sync_onu_optical): bentuk lama memuat onus lebih dulu
    # sehingga SELECT itu membuka transaksi yang tertahan
    # idle-in-transaction selama bulkwalk provisioning berjalan
    # pada jalur tanpa pra-baca, dan potret deskripsi/tautan
    # ONU menua selama walk.
    provisioning = prefetched_provisioning
    provisioning_error = None
    if isinstance(provisioning, Exception):
        # Kegagalan pra-baca sejajar (sync_olt_metrics): sebab yang
        # sama seperti fetch di sini gagal, turunan deskripsi tetap jalan.
        # Galat tak terduga hanya nama tipenya: provisioning_error
        # masuk hasil job yang tampil ke pengguna dalam cakupan
        # (pola _phase_error sync_olt_metrics).
        provisioning_error = (
            redacted_error_text(provisioning) if isinstance(provisioning, DriverError)
            else f"Provisioning pre-read failed: "
                 f"{type(provisioning).__name__}")
        provisioning = None
    try:
        if provisioning is None and provisioning_error is None:
            provisioning = await driver.fetch_provisioning()
    except DriverError as exc:
        provisioning_error = redacted_error_text(exc)
    # load_only kolom yang benar-benar dibaca/ditulis jalur ini (D12):
    # baris penuh memuat kolom terenkripsi dan telemetri yang tidak
    # dipakai metadata/provisioning.
    from sqlalchemy.orm import load_only

    onus = list((await db.execute(
        select(Onu).where(Onu.olt_id == olt.id, Onu.deleted_at.is_(None))
        .options(load_only(
            Onu.id, Onu.olt_id, Onu.pon_port_id, Onu.onu_index,
            Onu.serial_number, Onu.config_state,
            Onu.description, Onu.zone_id, Onu.splitter_id, Onu.splitter_port,
            Onu.address, Onu.contact, Onu.external_id, Onu.registered_at,
            Onu.distance_m, Onu.last_sync_at, Onu.line_profile_id,
            Onu.srv_profile_id, Onu.service_vlan_ids, Onu.vlan_id,
            Onu.download_speed_profile_id, Onu.upload_speed_profile_id))
    )).scalars())
    await olt_repo.lock_olt_for_write_phase(db, olt.id, claim=claim)
    stats = await _metadata_from_description(
        db, olt, onus, create_master=create_master,
        description_changed_ids=description_changed_ids or set(),
    )
    if provisioning is None:
        stats.update({"provisioning_failed": True,
                      "provisioning_error": provisioning_error})
    else:
        stats.update(await _provisioning_from_snmp(
            db, olt, provisioning, onus, now,
            exclude_positions=provisioning_exclude_positions or set()))
    stats["onus"] = len(onus)
    return stats


async def _metadata_from_description(db: AsyncSession, olt: Olt, onus: list[Onu],
                                     *, create_master: bool,
                                     description_changed_ids: set[int] | None = None) -> dict:
    """zone/alamat/ODP/kontak/extid/tanggal otorisasi dari `onus.description`.

    ONU di `description_changed_ids` (description device berubah siklus
    ini): turunan dihitung ulang penuh — token baru menautkan ulang, token
    hilang melepas tautan dan mengosongkan kolom turunan, port splitter
    dikosongkan bila splitter-nya berpindah atau lepas. ONU lain: hanya
    mengisi kolom yang masih kosong.

    Baris niat operator (config_state failed/initial/configuring,
    putaran 380) tidak pernah di-overwrite: authorize menulis
    deskripsi polos ke perangkat sehingga token zone/odb/extid
    hilang dari deskripsi, padahal pilihan operator di baris belum
    teraplikasi dan wajib bertahan untuk resync. Baris seperti itu
    hanya diisi kolom kosongnya.
    """
    changed = {onu.id for onu in onus
               if onu.id in (description_changed_ids or set())
               and not _operator_intent_row(onu)}
    intent_skipped = sum(
        1 for onu in onus
        if onu.id in (description_changed_ids or set())
        and _operator_intent_row(onu))
    structured = free_text = empty = 0
    filled = {"zone": 0, "splitter": 0, "address": 0, "registered_at": 0, "contact": 0,
              "external_id": 0}
    relinked = {"zone": 0, "splitter": 0}
    splitter_pon_skipped = 0
    splitter_owner_skipped = 0
    # Cache per nama supaya 246 ONU dengan 3 zone tidak jadi 246 query.
    zones: dict[str, int | None] = {}
    splitters: dict[tuple, tuple[int, int | None, int | None] | None] = {}
    # Pemilik zona splitter kandidat + zona splitter terpasang,
    # di-cache per id supaya penyelarasan zona tidak menjadi query
    # per ONU.
    zone_owners: dict[int, int | None] = {}
    splitter_zones: dict[int, int | None] = {}

    # Pra-resolusi master massal (putaran 267 E): siklus metadata
    # semenit sebelumnya membayar get_or_create_zone per nama
    # zone berbeda, get_or_create_splitter (kunci advisory +
    # query _find) per token ODP berbeda, scalar pemilik zone
    # per zone kandidat berbeda, dan scalar zone splitter per
    # splitter terpasang berbeda — ratusan statement per OLT per
    # menit untuk master yang hampir selalu sudah ada. Token
    # siklus ini diresolusi dulu dalam tiga statement massal
    # (find_zones_bulk, find_splitters_bulk, zone_owners_bulk);
    # token yang master-nya belum ada atau membutuhkan sentuhan
    # tulis jalur lama (ganti nama label terpanjang, isi kolom
    # code) jatuh ke get_or_create_* per token berbeda seperti
    # sebelumnya. Cache loop di bawah terisi dari pra-resolusi
    # ini; cabang fallback di dalam loop tetap hidup sebagai
    # jaring pengaman bila ada kunci yang tidak ter-seed.
    metas = []
    for onu in onus:
        raw_desc = onu.description or ""
        truncated = raw_desc.endswith("…")
        metas.append(parse_device_description(
            raw_desc[:-1] if truncated else onu.description,
            truncated=truncated))
    zone_names: dict[str, str] = {}
    for onu, meta in zip(onus, metas):
        if meta.zone and (onu.zone_id is None or onu.id in changed):
            zone_names.setdefault(
                master_data_service.normalize_master_name(meta.zone),
                meta.zone)
    if zone_names:
        zones.update(await master_data_service.find_zones_bulk(
            db, olt.owner_id, zone_names.values()))
        for loop_key, zone_name in zone_names.items():
            if loop_key not in zones:
                zone = await master_data_service.get_or_create_zone(
                    db, olt.owner_id, zone_name, create=create_master)
                zones[loop_key] = zone.id if zone else None
    splitter_requests: dict[tuple, tuple[str, int | None]] = {}
    for onu, meta in zip(onus, metas):
        if not (meta.splitter
                and (onu.splitter_id is None or onu.id in changed)):
            continue
        # Zone efektif yang akan dipakai loop untuk kunci
        # splitter ONU ini (cermin cabang zone di loop).
        zone_id = onu.zone_id
        if meta.zone and (onu.zone_id is None or onu.id in changed):
            zone_id = zones.get(
                master_data_service.normalize_master_name(meta.zone))
        elif onu.id in changed and not meta.zone \
                and onu.zone_id is not None:
            zone_id = None
        key = master_data_service.splitter_key(meta.splitter, zone_id)
        splitter_requests.setdefault(key, (meta.splitter, zone_id))
    existing_splitter_ids = {onu.splitter_id for onu in onus
                             if onu.splitter_id is not None}
    if splitter_requests or existing_splitter_ids:
        found, legacy_needed, seeded_zones, candidate_zone_ids = \
            await master_data_service.find_splitters_bulk(
                db, olt_id=olt.id,
                requests=[(key, name, zid) for key, (name, zid)
                          in splitter_requests.items()],
                existing_ids=existing_splitter_ids)
        splitters.update(found)
        splitter_zones.update(seeded_zones)
        for key, (splitter_name, zid) in splitter_requests.items():
            if key in found:
                continue
            splitter = await master_data_service.get_or_create_splitter(
                db, splitter_name, zone_id=zid, olt_id=olt.id,
                create=create_master)
            splitters[key] = (splitter.id,
                              getattr(splitter, "pon_port_id", None),
                              getattr(splitter, "zone_id", None)) \
                if splitter else None
            if splitter is not None:
                splitter_zones[splitter.id] = getattr(
                    splitter, "zone_id", None)
                if getattr(splitter, "zone_id", None) is not None:
                    candidate_zone_ids.add(splitter.zone_id)
        if candidate_zone_ids:
            zone_owners.update(await master_data_service.zone_owners_bulk(
                db, candidate_zone_ids))

    for onu, meta in zip(onus, metas):
        # Elipsis di ujung = penanda deskripsi terpotong batas kolom
        # (sync_service._clip_marked): token ekornya dibuang parser.
        if not onu.description:
            empty += 1
        elif meta.structured:
            structured += 1
        else:
            free_text += 1

        overwrite = onu.id in changed
        zone_id = onu.zone_id
        if meta.zone and (onu.zone_id is None or overwrite):
            key = master_data_service.normalize_master_name(meta.zone)
            if key not in zones:
                zone = await master_data_service.get_or_create_zone(
                    db, olt.owner_id, meta.zone, create=create_master
                )
                zones[key] = zone.id if zone else None
            zone_id = zones[key]
            if zone_id is not None and zone_id != onu.zone_id:
                onu.zone_id = zone_id
                filled["zone"] += 1
                if overwrite:
                    relinked["zone"] += 1
        elif overwrite and not meta.zone and onu.zone_id is not None:
            onu.zone_id = None
            zone_id = None
            relinked["zone"] += 1

        # Zona splitter yang ter-resolve siklus ini (None = splitter
        # tanpa zona; penanda _UNRESOLVED = tidak ter-resolve siklus
        # ini). Dipakai penyelarasan zona di bawah.
        linked_splitter_zone: int | None = None
        splitter_resolved = False
        if meta.splitter and (onu.splitter_id is None or overwrite):
            key = master_data_service.splitter_key(meta.splitter, zone_id)
            if key not in splitters:
                splitter = await master_data_service.get_or_create_splitter(
                    db, meta.splitter, zone_id=zone_id, olt_id=olt.id, create=create_master
                )
                splitters[key] = (splitter.id,
                                  getattr(splitter, "pon_port_id", None),
                                  getattr(splitter, "zone_id", None))\
                    if splitter else None
            candidate = splitters[key]
            candidate_foreign = False
            if candidate is not None and candidate[2] is not None:
                # Pencocokan kode ODP di master tidak menyaring
                # pemilik zona: splitter global (olt_id NULL) milik
                # pemilik lain bisa ter-resolve untuk token OLT ini.
                # Menautkannya menyeberangkan tenant (kapasitas dan
                # nama master pemilik lain menempel ke ONU ini),
                # jadi tautan dilewati seperti konflik PON.
                if candidate[2] not in zone_owners:
                    zone_owners[candidate[2]] = await db.scalar(
                        select(Zone.owner_id).where(Zone.id == candidate[2]))
                # Pemilik tak terbaca (baris zona hilang di antara
                # resolusi dan probe; FK splitter-zona membuat ini
                # praktis mustahil) bukan bukti asing: hanya pemilik
                # nyata yang berbeda yang melewati tautan.
                candidate_foreign = zone_owners[candidate[2]] is not None\
                    and zone_owners[candidate[2]] != olt.owner_id
            if candidate_foreign:
                splitter_owner_skipped += 1
                if overwrite and onu.splitter_id is not None:
                    onu.splitter_id = None
                    onu.splitter_port = None
                    relinked["splitter"] += 1
            elif candidate is not None and candidate[1] is not None\
                    and candidate[1] != onu.pon_port_id:
                # Token odb_ menunjuk splitter yang master-nya
                # terikat PON lain: menautkannya melanggar invariant
                # splitter-PON (edit info berikutnya ditolak).
                # Nama ODP tetap tampil dari token deskripsi;
                # tautan FK dilepas/dilewati sampai ikatan PON
                # splitter dibetulkan operator.
                splitter_pon_skipped += 1
                if overwrite and onu.splitter_id is not None:
                    onu.splitter_id = None
                    onu.splitter_port = None
                    relinked["splitter"] += 1
            elif candidate is not None:
                splitter_resolved = True
                linked_splitter_zone = candidate[2]
                if candidate[0] != onu.splitter_id:
                    onu.splitter_id = candidate[0]
                    filled["splitter"] += 1
                    if overwrite:
                        # Port milik splitter lama tidak berlaku di splitter baru.
                        onu.splitter_port = None
                        relinked["splitter"] += 1
        elif overwrite and not meta.splitter and onu.splitter_id is not None:
            onu.splitter_id = None
            onu.splitter_port = None
            relinked["splitter"] += 1

        # Zona mengikuti splitter terpasang (invariant yang sama
        # dengan update_info/authorize): pencocokan kode ODP bisa
        # menautkan splitter yang zona masternya berbeda dari token
        # zona deskripsi, dan bentuk lama membiarkan pasangan itu
        # tidak cocok — filter zona menyimpang dari zona splitter
        # dan edit info berikutnya ditolak (9 baris live WNG,
        # putaran 166). Zona master splitter menang; token zona
        # deskripsi tetap mengisi zona bila splitter tidak berzona
        # atau tidak terpasang. Penyelarasan dinilai untuk setiap
        # ONU ber-splitter (zona splitter di-cache per id): zona
        # manual operator tidak pernah tidak cocok dengan splitter
        # terpasang karena update_info menolaknya, jadi
        # ketidakcocokan yang ditemukan di sini adalah hasil
        # derivasi lama dan sembuh siklus ini juga.
        if onu.splitter_id is not None:
            sp_zone = linked_splitter_zone
            if not splitter_resolved:
                if onu.splitter_id not in splitter_zones:
                    splitter_zones[onu.splitter_id] = await db.scalar(
                        select(Splitter.zone_id).where(
                            Splitter.id == onu.splitter_id))
                sp_zone = splitter_zones[onu.splitter_id]
            if sp_zone is not None and onu.zone_id != sp_zone\
                    and not (_operator_intent_row(onu)
                             and onu.zone_id is not None):
                # Baris niat operator: zona pilihan operator tidak
                # ditimpa zona master splitter sebelum resync
                # membuktikan templatnya (putaran 380); mengisi
                # zona yang masih kosong tetap boleh.
                onu.zone_id = sp_zone
                filled["zone"] += 1
                if overwrite:
                    relinked["zone"] += 1

        # `descr_` kalau terstruktur; kalau description teks bebas, teks itu sendiri
        # adalah alamat (bentuk yang dipakai sebagian OLT) — bukan zone/ODP karangan.
        address = meta.address or meta.free_text
        if address and (not onu.address or overwrite):
            if onu.address != address[:500]:
                filled["address"] += 1
            onu.address = address[:500]
        elif overwrite and not address and onu.address:
            onu.address = None
        if meta.contact and (not onu.contact or overwrite):
            if onu.contact != meta.contact[:100]:
                filled["contact"] += 1
            onu.contact = meta.contact[:100]
        elif overwrite and not meta.contact and onu.contact:
            onu.contact = None
        if meta.external_id and (not onu.external_id or overwrite):
            if onu.external_id != meta.external_id[:50]:
                filled["external_id"] += 1
            onu.external_id = meta.external_id[:50]
        elif overwrite and not meta.external_id and onu.external_id:
            onu.external_id = None
        # `_authd_` = tanggal otorisasi NYATA dari perangkat. `registered_at` sebelumnya
        # diisi sync_service dengan waktu sync (bukan tanggal otorisasi); kalau perangkat
        # menyebut tanggalnya, nilai itu yang benar.
        if meta.authorized_on is not None:
            authorized = datetime.combine(meta.authorized_on, datetime.min.time(), tzinfo=UTC)
            if onu.registered_at is None or onu.registered_at != authorized:
                onu.registered_at = authorized
                filled["registered_at"] += 1

    return {"description_structured": structured, "description_free_text": free_text,
            "description_empty": empty,
            "description_overwrite_intent_skipped": intent_skipped,
            "splitter_pon_skipped": splitter_pon_skipped,
            "splitter_owner_skipped": splitter_owner_skipped,
            **{f"filled_{k}": v for k, v in filled.items()},
            **{f"relinked_{k}": v for k, v in relinked.items()}}


async def _provisioning_from_snmp(db: AsyncSession, olt: Olt, provisioning,
                                  onus: list[Onu], now: datetime,
                                  *, exclude_positions: set[tuple[int, int, int]] | None = None) -> dict:
    """Profil speed per arah, VLAN layanan, dan jarak — semuanya dari SNMP.

    `exclude_positions` = posisi yang serial device-nya tidak cocok
    atau tidak terverifikasi pada sinkron metadata pemanggil: cermin
    provisioning per posisi dilewati untuk posisi itu supaya profil/VLAN
    ONU device yang salah tidak menempel ke baris serial lama.
    Jalur metrik (sesudah inventaris CLI merekonsiliasi posisi) tidak
    mengirim pengecualian.
    """
    if hasattr(provisioning, "fetch_provisioning"):
        # Kompatibilitas pemanggil lama yang mengirim driver.
        provisioning = await provisioning.fetch_provisioning()
    by_position = await _onus_by_position(db, olt.id, onus)
    kbps = {(p.name, p.direction): p.kbps for p in provisioning.profiles}
    # Master VLAN mencakup baris global (olt_id NULL) plus baris OLT ini,
    # baris OLT menang atas global bernomor sama (urutan nulls_first lalu
    # dict ditimpa, pola _service_vlans): VLAN layanan yang hanya ada
    # sebagai master global tetap menjadi VLAN utama, bukan dikosongkan
    # tiap sinkron hanya karena barisnya global.
    # Kolom _primary_vlan saja (putaran 595): id/vlan_id/type/
    # is_active; JSONB uplink_ports dan kolom tampilan dibuang.
    vlan_rows = {v.vlan_id: v for v in (await db.execute(
        select(Vlan.id, Vlan.vlan_id, Vlan.type, Vlan.is_active).where(
            or_(Vlan.olt_id == olt.id, Vlan.olt_id.is_(None)))
        .order_by(Vlan.olt_id.nulls_first())
    )).all()}
    profile_cache: dict[tuple[str, str], int | None] = {}
    filled = {"download": 0, "upload": 0, "vlan": 0, "distance": 0, "service_vlans": 0}
    matched = 0
    # Penjaga walk gagal (DECISIONS.md): katalog profil kosong berarti
    # nama profil tidak bisa diresolusi — cermin profil dilewati. Per
    # arah: katalog arah itu terisi tetapi tidak ada satu pun baris
    # referensi arah itu ter-decode berarti walk referensi arah itu
    # tidak terbaca — cermin arah itu dilewati supaya tautan semua ONU
    # tidak terlepas massal, arah lain tetap jalan. Nama yang terbaca
    # tetapi tidak teresolusi (kbps hilang) mempertahankan tautan lama.
    # Penjaga VLAN: tidak ada satu pun baris VLAN ter-decode siklus ini
    # berarti walk VLAN gagal/terpotong, bukan "tidak ada service-port"
    # — cermin VLAN dilewati. Driver lama/test tanpa hitungan jatuh ke
    # bukti daftar VLAN terisi.
    profiles_read = bool(provisioning.profiles)
    ref_rows = getattr(provisioning, "profile_ref_rows", None)
    direction_read = {}
    for direction in ("download", "upload"):
        catalog_has = any(p.direction == direction for p in provisioning.profiles)
        refs_decoded = None if ref_rows is None else ref_rows.get(direction, 0)
        direction_read[direction] = profiles_read and not (
            catalog_has and refs_decoded == 0)
    vlan_rows_decoded = getattr(provisioning, "vlan_rows_decoded", 0) or sum(
        len(item.vlan_ids) for item in provisioning.onus)
    vlans_read = vlan_rows_decoded > 0
    profile_unresolved = 0

    excluded = exclude_positions or set()
    provisioning_excluded = 0
    # Kelengkapan per PON (D6): walk provisioning terpotong membuat
    # ONU PON itu tampak tanpa profil/VLAN. PON yang jumlah itemnya
    # kurang dari ONU dikenalnya tidak boleh melepas tautan atau
    # mengosongkan VLAN siklus ini; bukti positif (nama profil ada)
    # tetap diterapkan.
    known_per_pon: dict[tuple[int, int], int] = {}
    for key in by_position:
        known_per_pon[(key[0], key[1])] = known_per_pon.get((key[0], key[1]), 0) + 1
    items_per_pon: dict[tuple[int, int], int] = {}
    for item in provisioning.onus:
        items_per_pon[(item.slot, item.port)] =\
            items_per_pon.get((item.slot, item.port), 0) + 1
    incomplete_pons = {pon for pon, n in known_per_pon.items()
                       if items_per_pon.get(pon, 0) < n}
    # Kelengkapan per walk per PON (putaran 24): hitungan item di atas
    # adalah gabungan semua walk, jadi truncasi satu walk (referensi
    # profil atau VLAN) tertutupi item dari walk jarak dan PON ekor
    # tampak lengkap padahal walk itu tidak pernah mencapainya.
    # Jangkauan per walk dari driver menutup celah itu: walk naik per
    # PON berurutan, jadi PON sebelum PON jangkauan terbukti dilewati
    # utuh; PON jangkauan hanya utuh bila tidak ada PON dikenal
    # sesudahnya (berhenti di tengah PON itu tidak terbedakan dari
    # berhenti di ujung tabel); PON sesudah jangkauan tidak terbaca.
    # Roster = PON dikenal DB + PON item siklus ini (walk lain yang
    # mencapai PON lebih jauh adalah bukti truncasi walk ini).
    roster_pons = set(known_per_pon) | set(items_per_pon)
    max_roster_pon = max(roster_pons) if roster_pons else None
    walk_reach = getattr(provisioning, "walk_reach", None)

    def complete_pons(walk: str) -> set[tuple[int, int]] | None:
        """PON yang terbukti lengkap untuk walk ini; None = driver
        tidak melaporkan jangkauan (penjaga lama yang berlaku)."""
        if walk_reach is None:
            return None
        reach = walk_reach.get(walk)
        if reach is None:
            return set()
        reach_pon = (reach[0], reach[1])
        return {pon for pon in roster_pons
                if pon < reach_pon
                or (pon == reach_pon
                    and (max_roster_pon is None or reach_pon >= max_roster_pon))}

    walk_complete = {walk: complete_pons(walk)
                     for walk in ("download", "upload", "vlan")}

    def walk_ok(walk: str, pon: tuple[int, int]) -> bool:
        complete = walk_complete[walk]
        return complete is None or pon in complete

    profile_skipped_incomplete_walk = 0
    vlan_skipped_incomplete_walk = 0
    intent_skipped = 0
    serial_mismatch_skipped = 0
    serial_unverified_skipped = 0
    for item in provisioning.onus:
        if (item.slot, item.port, item.onu_id) in excluded:
            provisioning_excluded += 1
            continue
        onu = by_position.get((item.slot, item.port, item.onu_id))
        if onu is None:
            continue
        # Bukti serial posisi (putaran 90): cermin berbasis posisi
        # saja menempelkan profil/VLAN ONU perangkat yang salah ke
        # baris serial lama pada jendela pertukaran/pindah posisi
        # (provisioning pra-baca sejajar inventaris, atau posisi
        # berganti di antara dua bacaan). Putusan yang sama dengan
        # sinkron status/optik: mismatch dan unverified dilewati
        # siklus ini, legacy (driver tanpa serial) berperilaku lama.
        verdict = serial_verdict(
            getattr(item, "serial_number", None),
            getattr(onu, "serial_number", None))
        if verdict == "mismatch":
            serial_mismatch_skipped += 1
            continue
        if verdict == "unverified":
            serial_unverified_skipped += 1
            continue
        matched += 1
        row_changed = False
        # Baris niat operator (putaran 380): cermin profil dan VLAN
        # utama dilewati utuh, termasuk nilai positif perangkat,
        # supaya pilihan authorize yang belum teraplikasi tidak
        # hilang atau tertimpa sebelum resync membuktikannya.
        # service_vlan_ids dan distance di bawah tetap telemetri
        # perangkat yang diperbarui jujur.
        intent_row = _operator_intent_row(onu)
        if intent_row:
            intent_skipped += 1
        # Profil kecepatan mengikuti perangkat penuh (auto-sinkron 2026-12-03):
        # profil diganti lewat CLI -> tautan berpindah; profil dicabut ->
        # tautan lepas. Baris provisioning ONU ini ada berarti SNMP membaca
        # ONU-nya, jadi None di sini adalah "tidak ada profil", bukan
        # "tidak terbaca" — selama katalog profil terbaca (profiles_read).
        for device_name, direction, column in (() if intent_row else (
            (item.download_profile, "download", "download_speed_profile_id"),
            (item.upload_profile, "upload", "upload_speed_profile_id"),
        )):
            if not direction_read[direction]:
                continue
            if device_name is None and getattr(item, f"{direction}_unresolved", False):
                # Referensi profil ada tetapi namanya tidak teresolusi
                # katalog siklus ini: tautan lama dipertahankan, bukan
                # dilepas seolah profil dicabut perangkat.
                profile_unresolved += 1
                continue
            if device_name is None and (item.slot, item.port) in incomplete_pons:
                continue  # PON tidak lengkap: jangan lepas tautan (D6)
            if device_name is None and not walk_ok(direction, (item.slot, item.port)):
                # Walk referensi arah ini tidak terbukti melewati PON
                # ini utuh: None di sini bisa berarti baris referensi
                # tidak terbaca truncasi, bukan profil dicabut.
                profile_skipped_incomplete_walk += 1
                continue
            profile_id: int | None = None
            if device_name:
                key = (device_name, direction)
                if key not in profile_cache:
                    profile = await speed_profile_service.get_or_create_from_device(
                        db, olt.id, device_name, direction, kbps.get(key)
                    )
                    profile_cache[key] = profile.id if profile else None
                profile_id = profile_cache[key]
                if profile_id is None:
                    # Nama terbaca tetapi tidak teresolusi (kbps hilang dan
                    # belum ada baris master): tautan lama dipertahankan,
                    # bukan dihapus seolah profil dicabut perangkat.
                    profile_unresolved += 1
                    continue
            if getattr(onu, column) != profile_id:
                setattr(onu, column, profile_id)
                filled[direction] += 1
                row_changed = True
            # Nama profile di device dipakai lagi saat push/modify; simpan apa adanya.
            profile_name = device_name[:64] if device_name else None
            name_column = ("line_profile_id" if direction == "download"
                           else "srv_profile_id")
            if getattr(onu, name_column) != profile_name:
                setattr(onu, name_column, profile_name)
                row_changed = True

        # VLAN layanan: SELURUH daftar dari perangkat disimpan apa adanya (sumber centang
        # modal "Update attached VLANs"). Ini telemetri perangkat, bukan isian operator,
        # jadi selalu ditimpa — kalau tidak, ONU yang VLAN-nya diubah di OLT akan terus
        # menampilkan daftar lama. Nomor disimpan mentah: VLAN yang belum ada di master
        # tetap data nyata. `None` -> `[]` juga dihitung (NULL = belum pernah disinkron).
        pon_walk_ok = walk_ok("vlan", (item.slot, item.port))
        if vlans_read and not pon_walk_ok:
            # Walk VLAN tidak terbukti melewati PON ini utuh: daftar
            # VLAN item bisa potongan (service-port ekor tidak
            # terbaca), jadi daftar dan VLAN utama lama dipertahankan.
            vlan_skipped_incomplete_walk += 1
        # Baris VLAN posisi ini ada tetapi tidak terbaca (suffix
        # rusak / nilai gagal decode): daftar item parsial, bukan
        # bukti VLAN dicabut (putaran 107 D6).
        vlan_item_read = not getattr(item, "vlan_unresolved", False)
        if vlans_read and pon_walk_ok and vlan_item_read\
                and (item.slot, item.port) not in incomplete_pons\
                and onu.service_vlan_ids != item.vlan_ids:
            onu.service_vlan_ids = list(item.vlan_ids)
            filled["service_vlans"] += 1
            row_changed = True
        # VLAN utama mengikuti daftar layanan perangkat: dihitung ulang tiap
        # sinkron, bukan hanya diisi saat kosong — VLAN diganti/dicabut lewat
        # CLI langsung tercermin, termasuk kosong jujur bila tidak ada lagi
        # VLAN non-management di master. Hanya bila walk VLAN terbaca
        # (vlans_read): walk parsial tidak boleh mengosongkan VLAN primer.
        if vlans_read and pon_walk_ok and vlan_item_read\
                and not intent_row\
                and (item.slot, item.port) not in incomplete_pons:
            vlan = _primary_vlan(item.vlan_ids, vlan_rows)
            vlan_id = vlan.id if vlan is not None else None
            if onu.vlan_id != vlan_id:
                onu.vlan_id = vlan_id
                filled["vlan"] += 1
                row_changed = True
        if item.distance_m is not None:
            if onu.distance_m != item.distance_m:
                onu.distance_m = item.distance_m
                row_changed = True
            filled["distance"] += 1
        # Cap sinkron hanya bila baris berubah atau cap menua
        # (ambang core.signal): bentuk lama meng-UPDATE setiap
        # baris provisioning tiap siklus metrik penuh walau
        # cerminnya identik, semata untuk menggeser cap.
        if row_changed or sync_stamp_stale(
                onu.last_sync_at, now, SYNC_STAMP_MAX_AGE):
            onu.last_sync_at = now

    catalog_invalid = getattr(
        provisioning, "profile_catalog_invalid_rows", None) or {}
    return {"provisioning_rows": len(provisioning.onus), "provisioning_matched": matched,
            "provisioning_excluded_unverified": provisioning_excluded,
            "provisioning_serial_mismatch_skipped": serial_mismatch_skipped,
            "provisioning_serial_unverified_skipped": serial_unverified_skipped,
            "device_profiles": len(provisioning.profiles),
            "profile_catalog_invalid_rows_upload": int(
                catalog_invalid.get("upload", 0) or 0),
            "profile_catalog_invalid_rows_download": int(
                catalog_invalid.get("download", 0) or 0),
            "profile_catalog_incomplete": bool(
                catalog_invalid.get("upload") or catalog_invalid.get("download")),
            "vlan_rows_decoded": vlan_rows_decoded,
            "vlan_mirror_skipped": not vlans_read,
            "profile_unresolved_skipped": profile_unresolved,
            "profile_mirror_skipped_incomplete_walk": profile_skipped_incomplete_walk,
            "vlan_mirror_skipped_incomplete_walk": vlan_skipped_incomplete_walk,
            "provisioning_intent_rows_skipped": intent_skipped,
            **{f"filled_{k}": v for k, v in filled.items()}}


def _primary_vlan(vlan_ids: list[int], master: dict[int, Vlan]) -> Vlan | None:
    """VLAN layanan utama ONU = VLAN pertama yang BUKAN management.

    Aturan terkunci user: VLAN dari service-port, kecuali yang ditandai management di
    master (`vlans.type`). Tidak ada nomor yang di-hardcode sebagai management, dan VLAN
    yang belum ada di master tidak dipaksa dibuat di sini (itu tugas inventory).
    Semua VLAN ONU bertanda management -> None (jujur kosong). Baris master
    nonaktif tidak dipilih sebagai VLAN utama (jalur authorize menolak VLAN
    nonaktif; nomor mentahnya tetap tampil lewat service_vlan_ids).
    """
    for vlan_id in vlan_ids:
        row = master.get(vlan_id)
        if row is not None and row.type != "management"\
                and getattr(row, "is_active", True) is not False:
            return row
    return None


async def _onus_by_position(db: AsyncSession, olt_id: int,
                            onus: list[Onu]) -> dict[tuple[int, int, int], Onu]:
    """(slot, port, onu_index) -> baris ONU, tanpa query ulang baris ONU-nya."""
    ports = {pon_id: (slot, port) for pon_id, slot, port in (await db.execute(
        select(PonPort.id, PonPort.slot, PonPort.port).where(PonPort.olt_id == olt_id)
    ))}
    result: dict[tuple[int, int, int], Onu] = {}
    for onu in onus:
        position = ports.get(onu.pon_port_id)
        if position is not None and onu.onu_index is not None:
            result[(position[0], position[1], onu.onu_index)] = onu
    return result
