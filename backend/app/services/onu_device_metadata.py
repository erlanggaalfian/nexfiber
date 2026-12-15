"""Helper TERPISAH (tidak menyentuh parser bersama `drivers/zte_c320._parse_onu_metadata`)
untuk dua hal yang tampil kosong di Detail ONU: metadata terstruktur (zone/alamat/ODP/
tanggal otorisasi) dan daftar VLAN layanan per-ONU.

Semua fungsi di sini PURE (teks masuk, dataclass/list keluar) — tidak ada query DB, tidak
ada perintah ke device, jadi bisa diuji penuh dengan fixture (AGENTS.md: parser wajib
punya unit test fixture).

Sumber format `zone_..._descr_..._odb_..._authd_...` = aplikasi referensi pemilik
(`/home/kamal/smartolt/backend/db.php::parse_structured_description` +
`frontend/action/auth-onu.php` yang MENULIS string itu:
`name_{name}_zone_{zone}_descr_{address}_odb_{splitter}_authd_{YYYYMMDD}`).
Jadi delimiter ini kontrak eksplisit operator, bukan inferensi lokasi karangan.

Aturan anti-fabrikasi:
- field yang tidak ada di description tetap None — tidak ditebak dari field lain,
  TIDAK PERNAH diturunkan dari timestamp sync/registrasi;
- `zone`/`splitter` hanya teks dari device; pemetaan ke baris master `zones`/
  `splitters` BUKAN tugas file ini (butuh dedupe + scope owner, lihat QUEUE);
- VLAN tidak pernah diambil dari description (contoh operator tidak memuat VLAN) —
  hanya dari baris `service-port` running-config.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

# Token authd ditulis operator pada hari WIB (zona yang sama dengan
# scheduler, ekspor CSV, dan log aktivitas): "hari ini" untuk menilai
# tanggal masa depan tidak boleh bergantung zona host, karena host UTC
# menolak authd hari WIB yang sah pada 00:00-06:59 WIB sebagai masa
# depan (putaran 415).
_WIB = ZoneInfo("Asia/Jakarta")

# --- Metadata terstruktur dari `description` perangkat ------------------------------

# Delimiter ditulis dengan underscore pembatas; nilainya boleh memuat spasi, titik,
# garis miring, bahkan underscore (mis. "Griya_Rivera_Hills_C_15"), jadi tiap field
# berhenti di delimiter BERIKUTNYA yang dikenal, bukan di underscore pertama.
_DELIMS = ("zone", "descr", "odb", "authd", "contact", "name", "extid")
_NEXT = r"(?=_(?:" + "|".join(_DELIMS) + r")_|$)"

# Pola terkompilasi sekali (putaran 355 E): parse_zone_splitter
# adalah fallback per baris daftar Configured dan ekspor CSV
# (sampai 50.000 baris) dan parse_device_description jalan per
# ONU sinkron onboarding, tetapi bentuk lama membangun pola
# rf-string _field dan memakai re.search/re.sub berstring pola
# pada tiap panggilan (terukur lokal sekitar 18 us per
# description terstruktur, 11 us teks bebas tanpa token).
_FIELD_RES = {
    key: re.compile(rf"(?:^|_){key}_(.*?){_NEXT}", re.I | re.S)
    for key in _DELIMS
}
_TOKEN_RE = re.compile(r"(?:^|_)(?:" + "|".join(_DELIMS) + r")_", re.I)
# Token dikenal tepat di awal nilai field (putaran 648): field
# kosong yang ditulis rapat menempelkan token berikutnya
# langsung sesudah underscore-nya ("zone_descr_Jalan 1",
# "odb_authd_20250101"), dan pola _field yang hanya berhenti di
# "_<token>_" berikutnya menangkap teks token itu utuh sebagai
# nilai ("descr_Jalan 1", "authd_20250101") sehingga sinkron
# membuat master bernama sampah, padahal karakter yang sama
# juga dibaca sebagai token field berikutnya. Nilai yang
# diawali token dikenal adalah klaim kosong field ini; token
# berikutnya tetap terbaca sebagai fieldnya sendiri.
_VALUE_TOKEN_RE = re.compile(r"(?:" + "|".join(_DELIMS) + r")_", re.I)
_NEWLINE_RE = re.compile(r"\s*\r?\n\s*")
_ODP_PREFIX_RE = re.compile(r"^ODP\s+", re.I)
_COORD_TAIL_RE = re.compile(
    r"\s*lat\s+-?\d+\.?\d*\s+long\s+-?\d+\.?\d*.*$", re.I)
_AUTHD_TAIL_RE = re.compile(r"_(?:au(?:t(?:h(?:d)?)?)?)$", re.I)
# Token authd persis YYYYMMDD digit ASCII dan berhenti di delimiter
# berikutnya/akhir teks (putaran 615): \d{8} polos mengambil 8 digit
# pertama token 9 digit atau berhuruf (authd_202601011,
# authd_20260101x) menjadi tanggal karangan, dan \d menerima digit
# Unicode yang int() parse diam-diam. Lookahead menolak sisa
# alfanumerik apa pun sesudah 8 digit; "_" delimiter dan spasi
# tetap sah.
_AUTHD_RE = re.compile(r"(?:^|_)authd_([0-9]{8})(?![^\W_])", re.I)


def _field(desc: str, key: str, *, drop_tail: bool = False) -> str | None:
    pattern = _FIELD_RES[key]
    m = pattern.search(desc)
    if not m:
        return None
    # Token field yang sama berulang dinilai semua (putaran 618):
    # description terstruktur memuat satu token per field, jadi
    # "zone_A_zone_B" adalah dua klaim bertentangan dan memilih
    # yang pertama mengaitkan ONU ke zone/splitter yang belum
    # tentu benar. Klaim identik berulang tetap satu nilai sah;
    # klaim berbeda (termasuk kosong/"None" melawan nilai) membuat
    # field ini tidak terbaca, pola parser konflik repo lain.
    # Pencarian kedua mulai di ujung nilai pertama (posisi
    # delimiter berikutnya) supaya jalur satu token yang umum
    # hanya membayar satu search tambahan yang gagal.
    matches = [m]
    pos = m.end(1)
    while (m := pattern.search(desc, pos)) is not None:
        matches.append(m)
        pos = m.end(1)
    if drop_tail and matches[-1].end(1) >= len(desc):
        # Nilai field ini mencapai ujung teks terpotong: tokennya
        # belum tentu utuh (mis. odb_WNG-01B0 dari WNG-01B0102), jadi
        # tidak boleh dipakai membuat master atau relink. Klaim
        # terakhir yang terpotong juga tidak bisa dibuktikan
        # identik dengan klaim sebelumnya.
        return None
    values = {
        None if _VALUE_TOKEN_RE.match(m.group(1))
        else _clean(m.group(1).strip().strip("_").strip())
        for m in matches
    }
    return values.pop() if len(values) == 1 else None


def _clean(value: str | None) -> str | None:
    """Kosong/None/"None" (nilai literal yang ditulis aplikasi referensi) = tidak ada."""
    if value is None:
        return None
    value = value.strip()
    return None if value == "" or value.lower() == "none" else value


@dataclass
class DeviceMetadata:
    """Hasil parse satu `description` device. Semua opsional."""

    zone: str | None = None
    address: str | None = None
    splitter: str | None = None
    contact: str | None = None
    external_id: str | None = None
    authorized_on: date | None = None
    # description yang tersisa setelah semua token dikenali dibuang; dipakai sebagai
    # alamat kalau description memang teks bebas (mayoritas ONU OLT SBI).
    free_text: str | None = None
    structured: bool = False


def _splitter_token(desc: str, *, truncated: bool = False) -> str | None:
    """Token `odb_` bersih dari description yang sudah disatukan.

    Satu definisi pembersihan nama ODP untuk parse penuh dan parse
    ringan zone/splitter: awalan "ODP " dan jejak koordinat yang
    ditempel referensi dibuang, sisa token authd di ekor teks
    terpotong dibuang, lalu _clean menilai kekosongannya."""
    splitter = _clean(_field(desc, "odb", drop_tail=truncated))
    if splitter:
        splitter = _ODP_PREFIX_RE.sub("", splitter)
        # Referensi kadang menempelkan koordinat ke nama ODP; buang jejaknya.
        splitter = _COORD_TAIL_RE.sub("", splitter)
        # Description OLT dipotong di batas panjang: `_odb_X_auth` / `_aut` = sisa token authd.
        splitter = _AUTHD_TAIL_RE.sub("", splitter)
        splitter = _clean(splitter)
    return splitter


def parse_zone_splitter(description: str | None) -> tuple[str | None, str | None]:
    """(zone, splitter) tampilan dari description, tanpa parse penuh.

    Baris daftar Configured dan ekspor CSV hanya membaca dua token
    ini sebagai fallback nama master (onu_service._row dan
    _csv_cells_from_export_row), tetapi parse penuh ikut membayar
    pencarian descr/contact/extid/authd dan teks bebas per baris:
    terukur lokal putaran 117, fallback parse menyumbang 241 ms
    dari 347 ms serialisasi 5.000 baris ekspor. Hasilnya persis
    (meta.zone, meta.splitter) parse_device_description tanpa
    truncated: token yang tidak ada menghasilkan None dari _field
    yang sama, dan pembersihan splitter satu definisi di
    _splitter_token. Detail ONU dan sinkron tetap parse penuh
    karena membaca field lain."""
    if not description:
        return None, None
    # Gerbang substring (putaran 355 E): _field zone/odb
    # menuntut token "zone_"/"odb_" apa adanya, dan penyatuan
    # baris hanya mengganti whitespace dengan spasi sehingga
    # tidak bisa menciptakan token yang tidak ada. Teks bebas
    # tanpa kedua token (mayoritas fallback ekspor) selesai
    # tanpa satu pun regex.
    lowered = description.lower()
    has_zone = "zone_" in lowered
    has_odb = "odb_" in lowered
    if not has_zone and not has_odb:
        return None, None
    desc = description
    if "\n" in desc:
        desc = _NEWLINE_RE.sub(" ", desc)
    desc = desc.strip()
    return (_clean(_field(desc, "zone")) if has_zone else None,
            _splitter_token(desc) if has_odb else None)


def parse_device_description(description: str | None,
                             *, truncated: bool = False) -> DeviceMetadata:
    """`description` ONU -> metadata terstruktur.

    Toleran: description boleh (a) terstruktur penuh, (b) campuran (hanya `zone_` atau
    hanya `_authd_`), atau (c) teks bebas. Bentuk (c) TIDAK dipaksa jadi zone/ODP.
    `truncated=True` (teks terpotong batas kolom): field terakhir yang
    nilainya mencapai ujung teks dibuang karena tokennya belum tentu
    utuh; field yang diakhiri delimiter berikutnya tetap sah.
    """
    if not description:
        return DeviceMetadata()
    # OLT kadang hard-wrap baris panjang; satukan dulu supaya token tidak terpotong.
    desc = description
    if "\n" in desc:
        desc = _NEWLINE_RE.sub(" ", desc)
    desc = desc.strip()
    has_token = bool(_TOKEN_RE.search(desc))
    meta = DeviceMetadata(structured=has_token)
    if not has_token:
        meta.free_text = _clean(desc)
        return meta

    meta.zone = _clean(_field(desc, "zone", drop_tail=truncated))
    meta.address = _clean(_field(desc, "descr", drop_tail=truncated))
    meta.contact = _clean(_field(desc, "contact", drop_tail=truncated))
    meta.external_id = _clean(_field(desc, "extid", drop_tail=truncated))
    meta.splitter = _splitter_token(desc, truncated=truncated)
    meta.authorized_on = _parse_authd(desc)
    if meta.address is None:
        # "Alamat bebas_authd_20260425": teks sebelum token pertama adalah alamat.
        head = _TOKEN_RE.split(desc, maxsplit=1)[0]
        meta.free_text = _clean(head.strip(" _"))
    return meta


def _parse_authd(desc: str, today: date | None = None) -> date | None:
    """`_authd_YYYYMMDD` -> date. Tanggal tidak valid diabaikan (bukan ditebak).

    Rentang sah 2000-01-01 s/d hari ini WIB: tanggal masa depan atau
    sentinel epoch dari token rusak tidak boleh menjadi registered_at
    (menampilkan tanggal otorisasi karangan dan melumpuhkan logika
    bacaan-pertama reject_below yang membandingkan sampled_at >=
    registered_at). `today` hanya untuk tes; jalur produksi memakai
    hari WIB, bukan zona host (putaran 415).

    Token authd yang sama berulang dinilai semua (putaran 647,
    pola konflik _field putaran 618): description terstruktur
    memuat satu token authd, jadi dua tanggal berbeda adalah
    klaim bertentangan dan memilih yang pertama membuat
    registered_at bergantung urutan token. Klaim mustahil atau
    masa depan di samping klaim sah juga konflik (urutan
    sebaliknya selama ini menjawab tidak terbaca); klaim
    identik berulang tetap satu tanggal sah.
    """
    raws = _AUTHD_RE.findall(desc)
    if not raws:
        return None
    limit = today if today is not None else datetime.now(_WIB).date()
    claims: set[date | None] = set()
    for raw in raws:
        try:
            parsed = date(int(raw[:4]), int(raw[4:6]), int(raw[6:]))
        except ValueError:
            claims.add(None)
            continue
        claims.add(
            parsed if date(2000, 1, 1) <= parsed <= limit else None)
    return claims.pop() if len(claims) == 1 else None


# --- VLAN layanan per-ONU dari running-config ---------------------------------------

# `service-port <id> vport <n> user-vlan <inner> vlan <outer>` — nilai yang dipakai
# untuk display adalah angka SETELAH keyword `vlan` (sesuai instruksi user). `user-vlan`
# tetap diambil supaya selisih inner/outer bisa dilaporkan, tidak disembunyikan.
_SERVICE_PORT_RE = re.compile(
    r"^[ \t]*service-port\s+(?P<sp>\d+)\s+vport\s+(?P<vport>\d+)\s+"
    r"user-vlan\s+(?P<user_vlan>\d+)\s+vlan\s+(?P<vlan>\d+)(?:[ \t]+\S.*)?$",
    re.M | re.I,
)


@dataclass
class ServicePort:
    service_port: int
    vport: int
    user_vlan: int
    vlan: int


def parse_service_ports(config_text: str) -> list[ServicePort]:
    """Semua baris `service-port` satu stanza `interface gpon-onu_...` (urutan device).

    Token angka ribuan digit atau VLAN di luar 1..4094 adalah baris
    rusak: dilewati, bukan meledakkan parser dengan ValueError int().
    """
    ports: list[ServicePort] = []
    for m in _SERVICE_PORT_RE.finditer(config_text or ""):
        tokens = (m["sp"], m["vport"], m["user_vlan"], m["vlan"])
        if any(len(t) > 10 or not t.isascii() for t in tokens):
            continue
        sp, vport, user_vlan, vlan = (int(t) for t in tokens)
        if not (1 <= user_vlan <= 4094 and 1 <= vlan <= 4094):
            continue
        ports.append(ServicePort(sp, vport, user_vlan, vlan))
    return ports


def service_vlan_ids(config_text: str) -> list[int]:
    """VLAN layanan per-ONU, dedupe, urutan STABIL (urutan kemunculan di device).

    Tidak memilih "primary" satu VLAN saja: ONU multi-layanan (mis. 15 + 100) harus
    tampil utuh.
    """
    seen: list[int] = []
    for sp in parse_service_ports(config_text):
        if sp.vlan not in seen:
            seen.append(sp.vlan)
    return seen


@dataclass
class ServiceVlan:
    vlan_id: int  # nomor VLAN di perangkat (yang setelah keyword `vlan`)
    name: str | None = None  # dari master `vlans` kalau cocok (olt_id + vlan_id)
    is_management: bool = False  # master `vlans.type == "management"`
    in_master: bool = False  # False = ada di perangkat tapi belum ada di master


def classify_service_vlans(
    vlan_ids: list[int], master: Mapping[int, tuple[str | None, str | None]]
) -> list[ServiceVlan]:
    """Gabungkan VLAN device dengan master VLAN **OLT yang sama**.

    `master` = {vlan_id: (name, type)} hasil query `vlans` untuk olt_id ONU (plus VLAN
    global kalau pemanggil mau menggabungkannya). `is_management` HANYA dari
    `vlans.type == "management"` — tidak ada angka yang di-hardcode sebagai management.
    VLAN yang belum ada di master tetap ditampilkan (`in_master=False`): itu data nyata
    device, bukan error.
    """
    rows: list[ServiceVlan] = []
    for vid in vlan_ids:
        name, vtype = master.get(vid, (None, None))
        rows.append(ServiceVlan(
            vlan_id=vid, name=name,
            is_management=(vtype == "management"),
            in_master=vid in master,
        ))
    return rows


def display_service_vlans(rows: list[ServiceVlan]) -> list[ServiceVlan]:
    """Baris untuk kolom "VLAN" Detail ONU: VLAN management disembunyikan.

    Kalau SEMUA VLAN ONU bertanda management, hasilnya daftar KOSONG — pemanggil wajib
    menampilkan itu apa adanya (jujur), tidak jatuh balik ke VLAN management.
    """
    return [r for r in rows if not r.is_management]
