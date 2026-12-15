"""Master network (pool IP, ACL remote, profil VoIP) untuk UI prototipe.

Pemakaian pool dihitung dari IP nyata ONU (wan_ip_address untuk pool WAN,
ip_address untuk pool management) yang berada di dalam CIDR pool. Pool
global adalah sumber daya bersama semua OLT, jadi pemakaiannya dihitung
atas seluruh armada; pool per-OLT hanya membaca irisan OLT-nya sendiri
(_used_from_index), sehingga baris armada penuh tidak membocorkan
pemakaian OLT lain ke pool per-OLT. IP bebas berikutnya adalah alamat
host pertama yang belum dipakai ONU mana pun dan bukan gateway pool.
"""

import ipaddress

from sqlalchemy import and_, case, cast, exists, func, or_, select, text, true
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.changes import effective_changes
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    is_unique_violation,
)
from app.core.payload_int import payload_id
from app.core.rbac import SUPERADMIN, require_manager, scope_olt_ids, scoped
from app.models.network_masters import IpPool, RemoteAcl, VoipProfile
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.user import User
from app.repositories import olt_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.master_data import clean_name, clean_optional_text
from app.schemas.network_masters import (
    IpPoolIn,
    IpPoolOut,
    IpPoolPatch,
    RemoteAclIn,
    RemoteAclOut,
    RemoteAclPatch,
    VoipProfileIn,
    VoipProfileOut,
    VoipProfilePatch,
    _cidr,
    _codecs,
    _pool_cidr,
    _gateway,
    _sip_server,
    check_gateway_in_cidr,
)

_KINDS = ("wan", "management")
_CODECS = ("G.711", "G.729", "G.722")


def _validated_name(value) -> str:
    # clean_name(None) mengembalikan None dan nama >100 lolos:
    # keduanya sebelumnya menjadi baris NOT NULL/DataError mentah
    # (putaran 139).
    if not isinstance(value, str):
        raise ValidationAppError("Invalid name")
    try:
        cleaned = clean_name(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValidationAppError("Invalid name") from exc
    if not cleaned or len(cleaned) > 100:
        raise ValidationAppError("Invalid name")
    return cleaned


def _validated_note(values: dict) -> None:
    if "note" not in values or values["note"] is None:
        return
    note = values["note"]
    # Cermin clean_optional_text skema (putaran 294): strip,
    # kosong menjadi None, karakter kontrol ditolak — bukan
    # hanya \x00 dan panjang seperti sebelumnya, sehingga
    # "" dan "   " tidak tersimpan sebagai dua keadaan
    # berbeda dari tidak-ada.
    if not isinstance(note, str) or len(note) > 255\
            or any(ord(c) < 32 or ord(c) == 127 for c in note):
        raise ValidationAppError(
            "Note must be at most 255 characters without control characters")
    values["note"] = note.strip() or None


def _note_out(note) -> str | None:
    """Note tersimpan -> bentuk kanonis domain tulisnya.

    Satu definisi skema (clean_optional_text: spasi tepi
    dibuang, kosong menjadi None, karakter kontrol ditolak)
    plus plafon panjang mentah 255 yang sama dengan Field
    skema dan _validated_note: di luar domain tulis (bukan
    teks, kontrol, melebihi kolom) menjadi None, bukan
    ditampilkan apa adanya lalu ditolak 422 saat form
    menyimpannya kembali (putaran 514, pola putaran 508/511).
    Berlaku untuk note pool IP, ACL remote, dan profil VoIP,
    tiga master yang berbagi domain note yang sama."""
    if not isinstance(note, str) or len(note) > 255:
        return None
    try:
        return clean_optional_text(note)
    except ValueError:
        return None


def _name_out(name):
    """Nama master wajib tersimpan -> bentuk kanonis domain tulis.

    Satu definisi jalur tulis (_validated_name: spasi tepi
    dibuang, kosong/kontrol/hasil di atas 100 ditolak): baris
    warisan ber-spasi tepi sebelumnya tampil sebagai nilai yang
    tidak pernah dihasilkan jalur tulis, sehingga form yang
    menyimpannya kembali memicu perubahan palsu. Di luar domain
    tulis tampil apa adanya: nama wajib tidak boleh menjadi
    None atau dikarang, dan barisnya tidak boleh hilang dari
    daftar (putaran 538, pola nama master putaran 532 dan note
    putaran 514). Berlaku untuk pool IP, ACL remote, dan profil
    VoIP, tiga master yang berbagi domain nama yang sama."""
    try:
        return _validated_name(name)
    except ValidationAppError:
        return name


def _sip_server_out(sip_server):
    """Server SIP wajib tersimpan -> bentuk kanonis domain tulis.

    Satu definisi jalur tulis (_sip_server di atas
    normalize_host_token, plus plafon 255 _validate_voip_values):
    spasi tepi dan titik akar FQDN dibuang. Di luar domain tulis
    (bukan teks, host mustahil, loopback, kontrol, melebihi
    kolom) tampil apa adanya seperti nama wajib di atas: field
    ini tidak boleh menjadi None atau dikarang menjadi server
    lain (putaran 538)."""
    if not isinstance(sip_server, str) \
            or len(sip_server.strip()) > 255:
        return sip_server
    try:
        cleaned = _sip_server(sip_server)
    except (ValueError, AttributeError, TypeError):
        return sip_server
    return cleaned or sip_server


def _validated_olt_id(values: dict) -> None:
    if "olt_id" in values and values["olt_id"] is not None:
        from app.core.payload_int import payload_id

        values["olt_id"] = payload_id(values["olt_id"], "olt_id")


def _validate_pool_values(values: dict, *, allocation: bool = False) -> None:
    """Gerbang terakhir service untuk pool/ACL (putaran 115):
    validator skema yang sama dijalankan di sini supaya pemanggil
    non-router tidak bisa menyimpan CIDR IPv6/gateway mustahil
    yang meracuni daftar pool menjadi 500 persisten.

    allocation=True untuk pool IP: CIDR-nya wajib network
    unicast utuh (putaran 178), sama seperti skema IpPoolIn/
    IpPoolPatch. ACL remote tidak: 0.0.0.0/0 di sana berarti
    semua sumber."""
    if "name" in values:
        values["name"] = _validated_name(values["name"])
    if "cidr" in values:
        if not isinstance(values["cidr"], str):
            raise ValidationAppError("CIDR must be text")
        try:
            values["cidr"] = (_pool_cidr if allocation else _cidr)(
                values["cidr"])
        except (ValueError, TypeError) as exc:
            raise ValidationAppError(str(exc)) from exc
    if "gateway" in values:
        if values["gateway"] is not None\
                and not isinstance(values["gateway"], str):
            raise ValidationAppError("Gateway must be text")
        try:
            values["gateway"] = _gateway(values["gateway"])
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValidationAppError(str(exc)) from exc
    for field in ("kind", "purpose"):
        if field in values and values[field] not in _KINDS:
            raise ValidationAppError(f"{field} must be wan or management")
    _validated_olt_id(values)
    _validated_note(values)


def _validate_voip_values(values: dict) -> None:
    """Gerbang terakhir service profil VoIP (putaran 115)."""
    if "name" in values:
        values["name"] = _validated_name(values["name"])
    if "sip_server" in values:
        # None sebelumnya lolos _sip_server menjadi baris NOT NULL
        # mentah dan >255 menjadi DataError (putaran 139).
        if not isinstance(values["sip_server"], str)\
                or len(values["sip_server"].strip()) > 255:
            raise ValidationAppError("Invalid SIP server")
        try:
            values["sip_server"] = _sip_server(values["sip_server"])
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValidationAppError("Invalid SIP server") from exc
        if not values["sip_server"]:
            raise ValidationAppError("Invalid SIP server")
    if "sip_port" in values:
        # StrictInt skema menolak string digit; gerbang service
        # sama ketatnya (putaran 115), bukan dikanonikkan.
        port = values["sip_port"]
        if isinstance(port, bool) or not isinstance(port, int)\
                or not 1 <= port <= 65535:
            raise ValidationAppError("SIP port must be 1..65535")
    _validated_olt_id(values)
    _validated_note(values)
    if "codecs" in values:
        codecs = values["codecs"]
        # Plafon 3 cermin max_length skema (putaran 628, pola
        # plafon daftar service lain): tanpa ini daftar
        # sepanjang apa pun diterima lalu didedup diam-diam.
        # Dinilai atas daftar mentah sebelum dedup; jalur baca
        # warisan _codecs_out tidak ikut plafon ini.
        if isinstance(codecs, (list, tuple)) and len(codecs) > 3:
            raise ValidationAppError("At most 3 codecs")
        if not isinstance(codecs, (list, tuple)) or any(
                c not in _CODECS for c in codecs):
            raise ValidationAppError(
                "Codec must be one of G.711, G.729, G.722")
        values["codecs"] = _codecs(list(codecs))
    if "is_default" in values and not isinstance(values["is_default"], bool):
        raise ValidationAppError("is_default must be true or false")


def _codecs_out(raw: object) -> list[str]:
    """Codec tersimpan untuk respons: hanya anggota sah _CODECS.

    JSONB korup bukan daftar meledak list() TypeError (angka)
    atau terurai menjadi karakter (teks "G.711" menjadi
    ['G', '.', '7', ...] yang lolos list[str] dan berbohong ke
    UI); anggota di luar katalog codec bukan codec yang bisa
    ditampilkan/dipilih ulang. Satu definisi untuk semua jalur
    keluar VoIP (putaran 145)."""
    if not isinstance(raw, (list, tuple)):
        return []
    # Duplikat dibuang stabil seperti jalur tulis (_codecs):
    # constraint DB hanya membatasi anggota pada katalog, bukan
    # keunikan/panjang array, jadi baris warisan/suntingan manual
    # bisa mengulang codec sah tanpa batas dan respons tumbuh
    # mengikuti panjang JSONB, bukan jumlah codec unik (maks 3)
    # (putaran 435).
    return _codecs([c for c in raw if c in _CODECS])


def _master_conflict_message(exc: IntegrityError, name_message: str) -> str:
    """Pesan 409 per constraint (A3): bentrok default VoIP bukan
    bentrok nama."""
    from app.core.exceptions import integrity_constraint

    constraint = integrity_constraint(exc) or ""
    if "voip_default" in constraint:
        return "A default VoIP profile already exists for this scope"
    return name_message


def _is_unique_violation(exc: IntegrityError) -> bool:
    """Alias definisi bersama di core.exceptions (DRY): hanya pelanggaran
    unik yang menjadi 409 "nama sudah dipakai"."""
    return is_unique_violation(exc)


def _scope_filter(stmt, model, user: User):
    # Master ber-OLT yang OLT-nya sudah terhapus adalah zombie (D6):
    # tidak ditampilkan di daftar mana pun. Baris global tetap tampil.
    stmt = stmt.outerjoin(Olt, model.olt_id == Olt.id).where(
        (model.olt_id.is_(None)) | (Olt.deleted_at.is_(None)))
    scope = scope_olt_ids(user)
    if scope is None:
        return stmt
    return stmt.where((model.olt_id.is_(None)) | (model.olt_id.in_(scope)))


async def _check_master_write(db: AsyncSession, olt_id: int | None, user: User,
                              *, allow_deleted_cleanup: bool = False) -> None:
    """_check_olt_scope + jalan bersih-bersih zombie: hapus master
    milik OLT terhapus tetap boleh untuk manager, supaya baris zombie
    tidak terkunci selamanya oleh 404 scope."""
    if allow_deleted_cleanup and olt_id is not None:
        # Baris OLT ditahan FOR SHARE (putaran 298): scope
        # bersih-bersih dinilai dari keanggotaan akses OLT
        # terhapus, dan pencabutan akses (set_user_access
        # mengunci baris OLT) tidak boleh commit di antara
        # penilaian itu dan hapus master-nya.
        stmt = select(Olt.deleted_at).where(Olt.id == olt_id)
        bind = getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            stmt = stmt.with_for_update(read=True)
        deleted_at = await db.scalar(stmt)
        if deleted_at is not None:
            if user.role not in (SUPERADMIN, "admin"):
                raise ForbiddenError("Only a manager can delete a deleted OLT master")
            # Bersih-bersih zombie tetap dibatasi scope pemiliknya:
            # Admin tenant lain tidak boleh menghapus master OLT
            # terhapus tenant lain (di luar cakupan = 404). scope_olt_ids
            # tidak memfilter deleted_at, jadi keanggotaan OLT terhapus
            # milik sendiri tetap terbaca di sini.
            scope = scope_olt_ids(user)
            if scope is not None:
                in_scope = await db.scalar(
                    select(Olt.id).where(Olt.id == olt_id, Olt.id.in_(scope)))
                if in_scope is None:
                    raise NotFoundError("OLT not found")
            return
    await _check_olt_scope(db, olt_id, user)


async def _check_olt_scope(db: AsyncSession, olt_id: int | None, user: User) -> None:
    """Cek tulis master network terhadap cakupan OLT pemanggil.

    `scope_olt_ids` mengembalikan subquery Select (bukan himpunan id), jadi
    keanggotaan dicek lewat query keberadaan, bukan operator `in` Python
    (yang melempar TypeError dan membuat semua tulis ber-olt_id Admin
    berakhir 500). Baris global (olt_id NULL) berlaku untuk semua OLT:
    hanya Superadmin yang boleh menulisnya, sejalan katalog global ONU
    Types (PRD 3.7: Admin mengelola OLT miliknya)."""
    if olt_id is None:
        if user.role != SUPERADMIN:
            raise ForbiddenError("Global rows can only be changed by Superadmin")
        return
    # Keberadaan + belum terhapus dicek untuk SEMUA peran: sebelumnya
    # Superadmin (scope None) lolos tanpa cek, sehingga olt_id tak
    # dikenal meledak FK 409 generik dan OLT ter-soft-delete bisa
    # diikat master baru. Scope subquery juga tidak memfilter
    # deleted_at, jadi filter itu eksplisit di sini.
    # Baris OLT ditahan FOR SHARE sampai commit (putaran 298):
    # cek tanpa kunci membiarkan hapus/transfer/pencabutan akses
    # OLT commit di antara cek dan tulis master, dan master
    # lahir di bawah OLT yang sudah bukan milik pemanggil.
    if not await olt_repo.exists_active_share(
            db, olt_id, scope_olt_ids(user)):
        raise NotFoundError("OLT not found")


# Oktet IPv4 0-255: penjaga cast wan_ip_address (String) ke INET
# supaya nilai warisan rusak ("999.1.1.1", teks bebas) tidak
# meledakkan cast di SQL; nilai seperti itu memang dibuang
# _ip_index di Python, jadi menyaringnya di SQL tidak mengubah
# semantik, hanya menghentikannya menyeberang.
_IPV4_OCTET = r"(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
_IPV4_TEXT_RE = rf"^{_IPV4_OCTET}(\.{_IPV4_OCTET}){{3}}$"


def _ip_expr(kind: str):
    """Ekspresi IP bertipe INET untuk saringan rentang CIDR.

    ip_address sudah INET. wan_ip_address String(45): cast hanya
    di cabang CASE yang regex-nya lolos (pola _olt_warn_expr),
    nilai lain menjadi NULL dan tidak pernah cocok rentang.
    Regex dan cast menilai bentuk btrim: baris lama bisa
    menyimpan IP ber-spasi tepi dari jalur tulis sebelum
    normalisasi kanonis, dan penjaga bentrok IP WAN statis
    mengakui bentuk itu sebagai pemegang IP yang sama lewat
    btrim(wan_ip_address) (onu_repo.static_wan_ip_holder).
    Menilai teks mentah di sini membuang baris itu dari
    saringan rentang sehingga pool menawarkan IP yang sudah
    terpegang (putaran 653); _ip_index men-trim bentuk yang
    sama di Python."""
    if kind != "wan":
        return Onu.ip_address
    trimmed = func.btrim(Onu.wan_ip_address, " \t\n\r\f\v")
    return case(
        (trimmed.op("~")(_IPV4_TEXT_RE),
         cast(trimmed, INET)),
        else_=None)


def _pool_range_cond(pool, ip_expr):
    """Kondisi SQL "IP di dalam CIDR pool ini" (+ OLT-nya bila
    pool per-OLT), atau None untuk pool bukan IPv4.

    Rentang network..broadcast atas kolom INET bisa dijawab
    pemindaian rentang indeks btree ix_onus_ip_active; pool
    warisan IPv6/rusak tidak menyumbang baris, sama seperti
    penjaga versi _used_from_index."""
    try:
        network = ipaddress.ip_network(str(pool.cidr), strict=False)
    except ValueError:
        return None
    if not isinstance(network, ipaddress.IPv4Network):
        return None
    cond = and_(
        ip_expr >= cast(str(network.network_address), INET),
        ip_expr <= cast(str(network.broadcast_address), INET))
    if pool.olt_id is not None:
        cond = and_(cond, Onu.olt_id == pool.olt_id)
    return cond


async def _onu_ip_rows(db: AsyncSession, kind: str, user: User, *,
                       fleet_wide: bool = False,
                       pools=None) -> list[tuple[int, str]]:
    """(olt_id, ip) ONU aktif untuk satu jenis pool.

    Bawaan dibatasi scope OLT pemanggil. fleet_wide membaca seluruh
    armada: pool global adalah sumber daya bersama, jadi pemakaian
    dan IP bebas berikutnya harus menghitung ONU OLT mana pun,
    bukan hanya scope pembaca (sebelumnya Admin terbatas scope bisa
    ditawari next_free_ip yang sudah dipakai ONU di luar scope).
    Pool per-OLT tidak terpengaruh baris armada penuh karena
    _used_from_index hanya membaca irisan by_olt OLT-nya sendiri.

    pools (putaran 258 E): bila diberikan, query hanya
    mengembalikan baris yang IP-nya di dalam CIDR salah satu pool
    itu (pool per-OLT sekaligus dibatasi OLT-nya), bukan seluruh
    IP armada untuk diparse dan dibuang di Python. Bentuk lama
    menarik semua pasangan (OLT, IP) berbeda searmada pada tiap
    muat daftar pool dan membayar ipaddress.ip_address per baris
    (terukur lokal: parse+filter 50.000 baris sintetis 429 ms
    menjadi 4,3 ms sesudah saringan CIDR di SQL; baris yang
    menyeberang turun dari ±1,0 MB menjadi hanya IP terpakai di
    dalam pool). Hasil _used_from_index tidak berubah: baris di
    luar semua CIDR memang selalu dibuangnya, dan parse akhir
    tetap di _ip_index. pools=None mempertahankan kontrak lama
    (semua baris ter-scope) untuk pemanggil tanpa pool.

    Daftar pool memakai baris ini sekali per jenis, bukan satu pemindaian
    tabel onus per pool seperti sebelumnya. DISTINCT: konsumennya hanya
    membangun himpunan IP terpakai, jadi pasangan (OLT, IP) yang sama
    dari banyak ONU tidak perlu menyeberang berulang kali."""
    column = Onu.wan_ip_address if kind == "wan" else Onu.ip_address
    stmt = select(Onu.olt_id, column).distinct().where(
        Onu.deleted_at.is_(None), column.is_not(None))
    if pools is not None:
        ip_expr = _ip_expr(kind)
        conds = [c for c in (_pool_range_cond(p, ip_expr) for p in pools)
                 if c is not None]
        if not conds:
            return []
        stmt = stmt.where(or_(*conds))
    scope = None if fleet_wide else scope_olt_ids(user)
    if scope is not None:
        stmt = stmt.where(Onu.olt_id.in_(scope))
    return [(olt_id, str(value)) for olt_id, value in await db.execute(stmt)]


def _ip_index(rows: list[tuple[int, str]]) -> tuple[dict[int, list[ipaddress.IPv4Address]],
                                                     list[ipaddress.IPv4Address]]:
    """Parse baris IP sekali menjadi indeks per OLT + daftar datar.

    Bentuk lama mem-parse ulang seluruh baris armada untuk SETIAP
    pool (_used_from_rows per pool): daftar pool membayar
    pool x ONU panggilan ipaddress.ip_address, padahal hasil parse
    satu baris tidak bergantung pool-nya. Semantik lewatinya sama
    persis: nilai tak ter-parse dan alamat non-IPv4 dibuang, IP
    yang sama dari banyak ONU tetap satu entri himpunan di
    _used_from_index."""
    by_olt: dict[int, list[ipaddress.IPv4Address]] = {}
    flat: list[ipaddress.IPv4Address] = []
    for olt_id, value in rows:
        if isinstance(value, str):
            # Spasi tepi bukan bagian IP (putaran 653): bentuk
            # ter-trim yang sama dengan btrim saringan SQL
            # _ip_expr dan penjaga bentrok static_wan_ip_holder,
            # supaya IP WAN warisan ber-spasi terhitung terpakai
            # dan tidak ditawarkan lagi oleh next_free_ip.
            value = value.strip(" \t\n\r\f\v")
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            # Kolom INET ip_address bisa ber-netmask (10.0.0.1/24,
            # bentuk yang sama dengan penilaian PATCH putaran
            # 622): saringan rentang SQL meloloskannya, tetapi
            # ip_address menolak suffix-nya sehingga host
            # terpakai itu dibuang dan next_free_ip menawarkannya
            # lagi ke ONU lain (putaran 643). Bagian host-nya
            # adalah IP terpakainya; bentuk yang tetap tidak
            # ter-parse (suffix mustahil, teks sampah) dibuang
            # seperti sebelumnya.
            # Hanya bentuk ber-suffix yang dinilai ulang:
            # ip_interface polos menafsirkan "123" sebagai
            # 0.0.0.123, mengarang IP terpakai dari teks sampah.
            if not isinstance(value, str) or "/" not in value:
                continue
            try:
                ip = ipaddress.ip_interface(value).ip
            except ValueError:
                continue
        if not isinstance(ip, ipaddress.IPv4Address):
            continue
        by_olt.setdefault(olt_id, []).append(ip)
        flat.append(ip)
    return by_olt, flat


def _used_from_index(pool: IpPool, by_olt: dict[int, list[ipaddress.IPv4Address]],
                     flat: list[ipaddress.IPv4Address]) -> set[ipaddress.IPv4Address]:
    network = ipaddress.ip_network(str(pool.cidr), strict=False)
    candidates = flat if pool.olt_id is None else by_olt.get(pool.olt_id, [])
    # Kandidat selalu IPv4 (_ip_index membuang non-IPv4); pool
    # warisan IPv6 tidak boleh meledakkan `in` lintas versi
    # menjadi TypeError 500 (putaran 115).
    return {ip for ip in candidates
            if ip.version == network.version and ip in network}


def _used_from_rows(pool: IpPool, rows: list[tuple[int, str]]) -> set[ipaddress.IPv4Address]:
    return _used_from_index(pool, *_ip_index(rows))


async def _used_ips(db: AsyncSession, pool: IpPool, user: User) -> set[ipaddress.IPv4Address]:
    return _used_from_rows(pool, await _onu_ip_rows(
        db, pool.kind, user, fleet_wide=pool.olt_id is None,
        pools=[pool]))


def _next_free_ip(network: ipaddress.IPv4Network,
                  used: set[ipaddress.IPv4Address],
                  gateway: ipaddress.IPv4Address | None) -> str | None:
    """Alamat host bebas pertama tanpa memuat semua host: celah pertama
    dari himpunan terpakai terurut. Pool besar (di atas /16) sebelumnya
    selalu menjawab None karena daftar host dikosongkan."""
    start = int(network.network_address)
    end = int(network.broadcast_address)
    if network.prefixlen < 31:
        start += 1
        end -= 1
    blockers = sorted(int(ip) for ip in used)
    if gateway is not None and start <= int(gateway) <= end:
        blockers.append(int(gateway))
        blockers.sort()
    candidate = start
    for blocker in blockers:
        if blocker < candidate:
            continue
        if blocker > candidate:
            break
        candidate += 1
    return str(ipaddress.IPv4Address(candidate)) if candidate <= end else None


def _gateway_out(pool: IpPool, network) -> str | None:
    """Gateway tersimpan -> bentuk kanonis domain tulisnya.

    Satu definisi jalur tulis (_gateway + check_gateway_in_cidr):
    spasi tepi dibuang dan kosong menjadi None; di luar domain
    (bukan IPv4 sah, di luar CIDR pool, alamat network/broadcast
    pada prefix di bawah /31, pasangan IPv6 warisan) menjadi
    None. Nilai seperti itu tidak pernah menempati host pada
    perhitungan used/free/next_free_ip di bawah, jadi
    menampilkannya apa adanya mengklaim gateway terpasang yang
    tidak mereservasi apa pun dan ditolak 422 saat form
    menyimpannya kembali (putaran 511, pola putaran 508).
    CIDR dinilai dari network terparse yang sama dengan
    perhitungan, bukan teks tersimpan."""
    try:
        gateway = _gateway(pool.gateway)
        check_gateway_in_cidr(str(network), gateway)
    except (ValueError, AttributeError, TypeError):
        return None
    return gateway


def _pool_out(pool: IpPool, used: set[ipaddress.IPv4Address]) -> IpPoolOut:
    network = ipaddress.ip_network(str(pool.cidr), strict=False)
    gateway_text = _gateway_out(pool, network)
    if not isinstance(network, ipaddress.IPv4Network):
        # Pool warisan IPv6 (kolom CIDR menerima, jalur tulis kini
        # menolak): tampilkan apa adanya tanpa perhitungan host
        # IPv4 yang tidak berlaku; alokasi IPv6 belum didukung
        # sehingga next_free_ip jujur kosong (putaran 115).
        return IpPoolOut(
            id=pool.id, name=_name_out(pool.name), cidr=str(pool.cidr), kind=pool.kind,
            olt_id=pool.olt_id, gateway=gateway_text, note=_note_out(pool.note),
            total_addresses=network.num_addresses, used_addresses=0,
            free_addresses=network.num_addresses, next_free_ip=None)
    total = max(network.num_addresses - 2, 0) if network.prefixlen < 31 else network.num_addresses
    gateway = (ipaddress.IPv4Address(gateway_text)
               if gateway_text is not None else None)
    next_free = _next_free_ip(network, used, gateway)
    # used/free dihitung atas alamat HOST yang sama dengan yang bisa
    # ditawarkan next_free_ip: alamat network/broadcast yang tercatat
    # sebagai IP ONU (artefak bacaan) bukan pemakaian host, dan
    # gateway menempati satu alamat host yang tidak pernah ditawarkan.
    # Tanpa ini free_addresses bisa 1 sementara next_free_ip None
    # (gateway + satu ONU memenuhi /30) atau mengklaim 2 bebas padahal
    # hanya satu host yang bisa diberikan.
    host_start = int(network.network_address)
    host_end = int(network.broadcast_address)
    if network.prefixlen < 31:
        host_start += 1
        host_end -= 1
    used_hosts = {ip for ip in used if host_start <= int(ip) <= host_end}
    occupied = set(used_hosts)
    if gateway is not None and host_start <= int(gateway) <= host_end:
        occupied.add(gateway)
    return IpPoolOut(
        id=pool.id, name=_name_out(pool.name), cidr=str(pool.cidr), kind=pool.kind,
        olt_id=pool.olt_id, gateway=gateway_text, note=_note_out(pool.note),
        # Terpakai = semua alamat host yang ditempati (ONU +
        # gateway), supaya used+free selalu sama dengan total
        # (putaran 178: gateway dulu hilang dari penjumlahan).
        total_addresses=total, used_addresses=len(occupied),
        free_addresses=max(total - len(occupied), 0), next_free_ip=next_free)


def _canonical_list_olt(olt_id: int | None) -> int | None:
    """Id kanonis olt_id eksplisit daftar (payload_id, putaran
    121), sinkron tanpa query: putusan keberadaan/scope OLT ikut
    statement halaman _master_page_with_total sebagai kolom
    EXISTS (putaran 548), bukan probe scalar terpisah. Bentuk id
    rusak tetap 422 sebelum query apa pun."""
    if olt_id is None:
        return None
    return payload_id(olt_id, "olt_id")


async def _master_page_with_total(db: AsyncSession, model, user: User,
                                  olt_id: int | None, limit: int,
                                  offset: int) -> tuple[list, int]:
    """Halaman master network + total dalam satu statement.

    Bentuk lama membaca baris halaman lalu total pada
    statement terpisah (putaran 319 B319-1): baris yang
    dibuat/dihapus di antara keduanya membuat X-Total-Count
    menilai himpunan lain dari baris yang disajikan. CTE
    halaman + CTE total LEFT JOIN (pola TR-069 putaran 308
    B2) membaca keduanya dari snapshot yang sama, dan ekor
    paginasi kosong tetap membawa total."""
    ids = _scope_filter(select(model.id), model, user)
    if olt_id is not None:
        ids = ids.where((model.olt_id.is_(None)) | (model.olt_id == olt_id))
    page = (ids.order_by(model.name, model.id)
            .limit(limit).offset(offset).cte("page"))
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    stmt = (select(model, total_cte.c.n)
            .select_from(total_cte)
            .outerjoin(page, true())
            .outerjoin(model, model.id == page.c.id)
            .order_by(model.name, model.id))
    if olt_id is not None:
        # Gerbang olt_id eksplisit ikut statement ini sebagai
        # kolom EXISTS ter-scope di baris pembawa total
        # (putaran 548, pola speed-profiles putaran 547): bentuk
        # lama menembak probe scalar _validate_list_olt sebelum
        # statement halaman, dan daftar ACL/VoIP tidak bersnapshot
        # baca bersama, jadi OLT yang dihapus/dicabut aksesnya di
        # antara keduanya tetap menyajikan halamannya (termasuk
        # baris global) dengan 200, bukan 404. CTE total selalu
        # menghasilkan minimal satu baris, jadi ekor paginasi
        # kosong pun membawa putusan gerbang. Saringan
        # deleted_at + scope sama persis dengan probe lama.
        gate = exists(scoped(
            select(Olt.id).where(Olt.id == olt_id,
                                 Olt.deleted_at.is_(None)),
            Olt.id, scope_olt_ids(user)))
        stmt = stmt.add_columns(gate.label("olt_filter_ok"))
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    if olt_id is not None and not rows[0][2]:
        # olt_id eksplisit di luar scope / terhapus / tidak ada
        # = 404, bukan 200 berisi baris global saja (A1).
        raise NotFoundError("OLT not found")
    total = int(rows[0][1] or 0)
    return [row[0] for row in rows if row[0] is not None], total


async def list_ip_pools_page(db: AsyncSession, user: User,
                             olt_id: int | None = None, *,
                             limit=None, offset=0
                             ) -> tuple[list[IpPoolOut], int]:
    """Halaman daftar pool IP + total ter-scope (putaran
    286): jalur API terplafon MASTER_LIST_MAX tanpa limit;
    indeks pemakaian IP hanya dibangun untuk pool halaman.
"""
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset)
    # Halaman pool dan indeks pemakaian IP satu snapshot
    # (putaran 328 E328-1): bentuk lama membaca baris IP
    # pengayaan sesudah statement halaman, jadi pool yang
    # CIDR-nya diubah di antaranya menampilkan used/next_free
    # dari himpunan IP saat lain terhadap CIDR lama.
    from app.core.db import begin_read_snapshot

    olt_id = _canonical_list_olt(olt_id)
    user = await begin_read_snapshot(db, user)
    pools, total = await _master_page_with_total(
        db, IpPool, user, olt_id, limit, offset)
    return await _pool_outs(db, pools, user), total


async def _pool_outs(db: AsyncSession, pools, user: User) -> list[IpPoolOut]:
    # Indeks IP dibangun sekali per jenis (parse sekali per baris),
    # bukan sekali per pool: pool per-OLT hanya memindai IP OLT-nya.
    # Bila ada pool global dalam daftar, barisnya searmada penuh
    # supaya pemakaian pool global jujur untuk pembaca terbatas
    # scope; irisan by_olt pool per-OLT tidak berubah oleh baris
    # OLT lain.
    fleet_wide = any(p.olt_id is None for p in pools)
    # Saringan CIDR per jenis di SQL (putaran 258 E): satu query
    # per jenis tetap, tetapi hanya baris di dalam CIDR pool
    # jenis itu yang menyeberang dan di-parse.
    index_by_kind = {kind: _ip_index(await _onu_ip_rows(
        db, kind, user, fleet_wide=fleet_wide,
        pools=[p for p in pools if p.kind == kind]))
        for kind in {p.kind for p in pools}}
    return [_pool_out(pool, _used_from_index(pool, *index_by_kind[pool.kind]))
            for pool in pools]


async def _check_pool_overlap(db: AsyncSession, *, kind: str, cidr: str,
                              olt_id: int | None,
                              exclude_id: int | None = None) -> None:
    """Tolak pool yang CIDR-nya tumpang tindih pool se-jenis dan
    se-cakupan (putaran 271): dua pool seperti itu adalah satu
    domain alokasi yang sama, keduanya menawarkan next_free_ip
    yang sama dan menghitung pemakaian atas himpunan IP yang
    sama, jadi operator baru ditolak penjaga IP statis ganda di
    hilir atas IP yang disarankan aplikasi sendiri. Beda jenis
    adalah domain L2 berbeda (VLAN WAN vs VLAN manajemen) dan
    global vs per-OLT adalah cakupan berbeda, jadi keduanya
    tidak dibandingkan.

    Kunci advisory per jenis (pola kunci overlap rute VPN)
    menyerialkan cek+insert dua tulis bersamaan: tanpa kunci,
    dua buat bersamaan sama-sama membaca daftar lama dan lolos.
    Baris warisan IPv6/rusak dilewati: pool baru selalu IPv4
    unicast (putaran 178) dan baris seperti itu tidak menyumbang
    alokasi IPv4 mana pun."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"nexfiber_ip_pools:{kind}"})
    try:
        network = ipaddress.ip_network(str(cidr), strict=False)
    except ValueError:
        return
    if not isinstance(network, ipaddress.IPv4Network):
        return
    # Pool milik OLT ter-soft-delete adalah zombie: daftar
    # pool menyembunyikannya (_scope_filter) dan tidak ada
    # alokasi yang bisa diambil darinya (ONU OLT itu ikut
    # terhapus), jadi ia tidak boleh menolak pool baru
    # dengan 409 yang menyebut pool tak terlihat di daftar
    # mana pun (putaran 313 B313-2). Pool global dan pool
    # OLT hidup tetap dibandingkan persis seperti sebelumnya.
    rows = await db.execute(
        select(IpPool.id, IpPool.name, IpPool.cidr, IpPool.kind,
               IpPool.olt_id)
        .outerjoin(Olt, IpPool.olt_id == Olt.id)
        .where(IpPool.kind == kind,
               (IpPool.olt_id.is_(None))
               | (Olt.deleted_at.is_(None))))
    for other_id, other_name, other_cidr, other_kind, other_olt in rows:
        if other_kind != kind:
            continue
        # Pasangan global vs per-OLT ikut dibandingkan
        # (putaran 304 A4): pool global menghitung pemakaian
        # se-armada, jadi pool per-OLT yang tumpang tindih
        # dengannya bisa menawarkan IP yang sudah dipakai ONU
        # di OLT lain dan penjaga per-OLT meloloskannya.
        # Pasangan per-OLT beda OLT tetap terpisah domainnya.
        if other_olt != olt_id and other_olt is not None \
                and olt_id is not None:
            continue
        if exclude_id is not None and int(other_id) == int(exclude_id):
            continue
        try:
            other = ipaddress.ip_network(str(other_cidr), strict=False)
        except ValueError:
            continue
        if not isinstance(other, ipaddress.IPv4Network):
            continue
        if network.overlaps(other):
            raise ConflictError(
                f"IP pool CIDR {cidr} overlaps pool {other_name} "
                f"({other_cidr}) of the same kind in a shared "
                f"allocation scope")


async def create_ip_pool(db: AsyncSession, body: IpPoolIn, user: User) -> IpPoolOut:
    require_manager(user)
    values = body.model_dump()
    _validate_pool_values(values, allocation=True)
    try:
        check_gateway_in_cidr(values["cidr"], values.get("gateway"))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    await _check_olt_scope(db, values.get("olt_id"), user)
    await _check_pool_overlap(db, kind=values["kind"], cidr=values["cidr"],
                              olt_id=values.get("olt_id"))
    pool = IpPool(**values)
    db.add(pool)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("Pool name already in use") from exc
        raise
    await log_activity(db, action="ip_pool.create", entity_type="ip_pool",
                       entity_id=str(pool.id), success=True, user_id=user.id,
                       olt_id=pool.olt_id, after={"name": pool.name, "cidr": str(pool.cidr)})
    await db.commit()
    return _pool_out(pool, await _used_ips(db, pool, user))


async def _get_master_for_update(db: AsyncSession, model, row_id: int):
    """Baris master terkunci FOR UPDATE + populate_existing.

    Satu definisi untuk semua jalur tulis master network
    (putaran 298, DRY dari pola update_ip_pool putaran 274):
    update/delete tanpa kunci menilai scope dan keadaan akhir
    dari potret pra-kunci — dua PATCH bersamaan kehilangan
    perubahan satu sama lain, dan PATCH yang kalah balapan
    dengan DELETE meledak StaleDataError 500 saat flush atas
    baris yang sudah terhapus. Kunci membuat yang menunggu
    membaca keadaan ter-commit terbaru (atau None sesudah
    hapus commit, dijawab 404 jujur). Sesi non-Postgres (fake
    tes) memakai db.get seperti sebelumnya."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        return await db.scalar(
            select(model).where(model.id == row_id)
            .with_for_update()
            .execution_options(populate_existing=True))
    return await db.get(model, row_id)


async def update_ip_pool(db: AsyncSession, pool_id: int, body: IpPoolPatch, user: User) -> IpPoolOut:
    require_manager(user)
    pool_id = payload_id(pool_id, "pool_id")
    # Kunci baris pool FOR UPDATE sebelum menilai keadaan akhir
    # (putaran 274): dua PATCH bersamaan (CIDR menyempit dan
    # gateway berpindah) sebelumnya sama-sama menilai
    # check_gateway_in_cidr atas potret basi lalu sama-sama
    # commit, menyisakan gateway di luar CIDR. Kunci advisory
    # overlap tidak menolong PATCH gateway murni yang tidak
    # mengambilnya.
    pool = await _get_master_for_update(db, IpPool, pool_id)
    if pool is None:
        raise NotFoundError("IP pool not found")
    await _check_olt_scope(db, pool.olt_id, user)
    values = body.model_dump(exclude_unset=True)
    _validate_pool_values(values, allocation=True)
    if "olt_id" in values:
        await _check_olt_scope(db, values["olt_id"], user)
    # Keadaan akhir (lama + patch) harus tetap sah: gateway di
    # dalam CIDR. Penilaian hanya bila patch menyentuh cidr atau
    # gateway (putaran 332, prinsip cek overlap di bawah): pool
    # warisan IPv6 bergateway IPv4 sebelumnya terkunci dari
    # suntingan nama/note tak terkait karena pasangan warisannya
    # dinilai ulang, padahal jalur tulis kini memang menolak
    # membuat pasangan itu dan suntingan tak terkait tidak
    # memperburuknya.
    if {"cidr", "gateway"} & set(values):
        try:
            check_gateway_in_cidr(values.get("cidr", str(pool.cidr)),
                                  values.get("gateway", pool.gateway))
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
    changed = effective_changes(pool, values)
    if not changed:
        return _pool_out(pool, await _used_ips(db, pool, user))
    # Cek tumpang tindih hanya bila domain alokasi berubah: pool
    # warisan yang sudah tumpang tindih sebelum penjaga putaran
    # 271 tidak boleh terkunci dari suntingan tak terkait.
    if {"cidr", "kind", "olt_id"} & set(changed):
        await _check_pool_overlap(
            db, kind=values.get("kind", pool.kind),
            cidr=values.get("cidr", str(pool.cidr)),
            olt_id=values.get("olt_id", pool.olt_id),
            exclude_id=pool.id)
    for key, value in changed.items():
        setattr(pool, key, value)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("Pool name already in use") from exc
        raise
    await log_activity(db, action="ip_pool.update", entity_type="ip_pool",
                       entity_id=str(pool.id), success=True, user_id=user.id,
                       olt_id=pool.olt_id, after={"name": pool.name, "changed": sorted(changed)})
    await db.commit()
    return _pool_out(pool, await _used_ips(db, pool, user))


async def delete_ip_pool(db: AsyncSession, pool_id: int, user: User) -> None:
    require_manager(user)
    pool_id = payload_id(pool_id, "pool_id")
    # Kunci baris sebelum cek scope + hapus (putaran 298):
    # tanpa kunci, PATCH bersamaan yang commit di tengah
    # membuat hapus menilai olt_id basi, dan PATCH yang
    # menunggu hapus commit meledak StaleDataError.
    pool = await _get_master_for_update(db, IpPool, pool_id)
    if pool is None:
        raise NotFoundError("IP pool not found")
    await _check_master_write(db, pool.olt_id, user, allow_deleted_cleanup=True)
    await log_activity(db, action="ip_pool.delete", entity_type="ip_pool",
                       entity_id=str(pool.id), success=True, user_id=user.id,
                       olt_id=pool.olt_id, after={"name": pool.name})
    await db.delete(pool)
    await db.commit()


def _acl_out(row: RemoteAcl) -> RemoteAclOut:
    """Satu titik keluar respons ACL (daftar/buat/ubah): note
    lewat _note_out yang sama dengan pool dan VoIP, bukan
    konstruksi RemoteAclOut tersebar per jalur (putaran 514)."""
    return RemoteAclOut(
        id=row.id, name=_name_out(row.name), cidr=str(row.cidr),
        purpose=row.purpose, olt_id=row.olt_id,
        note=_note_out(row.note))


async def list_acls_page(db: AsyncSession, user: User,
                         olt_id: int | None = None, *,
                         limit=None, offset=0
                         ) -> tuple[list[RemoteAclOut], int]:
    """Halaman daftar ACL remote + total ter-scope
    (putaran 286): jalur API terplafon MASTER_LIST_MAX."""
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset)
    olt_id = _canonical_list_olt(olt_id)
    rows, total = await _master_page_with_total(
        db, RemoteAcl, user, olt_id, limit, offset)
    return [_acl_out(r) for r in rows], total


async def create_acl(db: AsyncSession, body: RemoteAclIn, user: User) -> RemoteAclOut:
    require_manager(user)
    values = body.model_dump()
    _validate_pool_values(values)
    await _check_olt_scope(db, values.get("olt_id"), user)
    row = RemoteAcl(**values)
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("ACL name already in use") from exc
        raise
    await log_activity(db, action="remote_acl.create", entity_type="remote_acl",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name, "cidr": str(row.cidr)})
    await db.commit()
    return _acl_out(row)


async def update_acl(db: AsyncSession, acl_id: int, body: RemoteAclPatch, user: User) -> RemoteAclOut:
    require_manager(user)
    acl_id = payload_id(acl_id, "acl_id")
    row = await _get_master_for_update(db, RemoteAcl, acl_id)
    if row is None:
        raise NotFoundError("ACL not found")
    await _check_olt_scope(db, row.olt_id, user)
    values = body.model_dump(exclude_unset=True)
    _validate_pool_values(values)
    if "olt_id" in values:
        await _check_olt_scope(db, values["olt_id"], user)
    changed = effective_changes(row, values)
    if not changed:
        return _acl_out(row)
    for key, value in changed.items():
        setattr(row, key, value)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("ACL name already in use") from exc
        raise
    await log_activity(db, action="remote_acl.update", entity_type="remote_acl",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name, "changed": sorted(changed)})
    await db.commit()
    return _acl_out(row)


async def delete_acl(db: AsyncSession, acl_id: int, user: User) -> None:
    require_manager(user)
    acl_id = payload_id(acl_id, "acl_id")
    row = await _get_master_for_update(db, RemoteAcl, acl_id)
    if row is None:
        raise NotFoundError("ACL not found")
    await _check_master_write(db, row.olt_id, user, allow_deleted_cleanup=True)
    await log_activity(db, action="remote_acl.delete", entity_type="remote_acl",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name})
    await db.delete(row)
    await db.commit()


def _voip_out(row: VoipProfile) -> VoipProfileOut:
    """Satu titik keluar respons VoIP (daftar/buat/ubah): codecs
    lewat _codecs_out dan note lewat _note_out yang sama dengan
    pool dan ACL, bukan konstruksi tersebar per jalur
    (putaran 514)."""
    return VoipProfileOut(
        id=row.id, name=_name_out(row.name),
        sip_server=_sip_server_out(row.sip_server),
        sip_port=row.sip_port, codecs=_codecs_out(row.codecs),
        olt_id=row.olt_id, is_default=row.is_default,
        note=_note_out(row.note))


async def list_voip_profiles_page(db: AsyncSession, user: User,
                                  olt_id: int | None = None, *,
                                  limit=None, offset=0
                                  ) -> tuple[list[VoipProfileOut], int]:
    """Halaman daftar profil VoIP + total ter-scope
    (putaran 286): jalur API terplafon MASTER_LIST_MAX."""
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset)
    olt_id = _canonical_list_olt(olt_id)
    rows, total = await _master_page_with_total(
        db, VoipProfile, user, olt_id, limit, offset)
    return [_voip_out(r) for r in rows], total


async def _lock_voip_default(db: AsyncSession) -> None:
    """Kunci advisory tunggal penukar default VoIP (putaran 320 A6).

    Tukar default antar-scope bersamaan (profil A pindah ke scope
    B sebagai default, profil B pindah ke scope A sebagai
    default) membentuk siklus: masing-masing mengunci barisnya
    FOR UPDATE lalu _clear_other_voip_defaults menunggu baris
    default scope tujuan yang dipegang lawannya -> 40P01 -> 409
    semu. Satu kunci advisory global yang diambil SEBELUM kunci
    baris menyerialkan semua penukar default (buat dan ubah),
    jadi clear tidak pernah menunggu baris yang pemiliknya
    menunggu kunci ini. Sesi non-Postgres (fake tes) tidak punya
    transaksi bersamaan dan melewati kunci, pola
    _get_master_for_update."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": "nexfiber_voip_default"})


async def _clear_other_voip_defaults(db: AsyncSession, olt_id: int | None,
                                     keep_id: int | None) -> None:
    """Satu is_default per scope (per OLT, atau global): matikan default
    lain dalam transaksi yang sama. Indeks parsial unik di DB menjadi
    penjaga balapan."""
    from sqlalchemy import update

    stmt = update(VoipProfile).where(VoipProfile.is_default.is_(True))
    stmt = stmt.where(VoipProfile.olt_id.is_(None)) if olt_id is None\
        else stmt.where(VoipProfile.olt_id == olt_id)
    if keep_id is not None:
        stmt = stmt.where(VoipProfile.id != keep_id)
    await db.execute(stmt.values(is_default=False))


async def create_voip_profile(db: AsyncSession, body: VoipProfileIn, user: User) -> VoipProfileOut:
    require_manager(user)
    values = body.model_dump()
    _validate_voip_values(values)
    await _check_olt_scope(db, values.get("olt_id"), user)
    if not values["codecs"]:
        raise ValidationAppError("Select at least one codec")
    if values["is_default"]:
        await _lock_voip_default(db)
        await _clear_other_voip_defaults(db, values.get("olt_id"), None)
    row = VoipProfile(**values)
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError(_master_conflict_message(exc, "VoIP profile name already in use")) from exc
        raise
    await log_activity(db, action="voip_profile.create", entity_type="voip_profile",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name})
    await db.commit()
    return _voip_out(row)


async def update_voip_profile(db: AsyncSession, profile_id: int, body: VoipProfilePatch,
                              user: User) -> VoipProfileOut:
    require_manager(user)
    profile_id = payload_id(profile_id, "profile_id")
    values = body.model_dump(exclude_unset=True)
    _validate_voip_values(values)
    # Kunci advisory default diambil sebelum kunci baris bila
    # keadaan akhir mungkin default (putaran 320 A6, lihat
    # _lock_voip_default). Keadaan akhir diintip dari bacaan
    # tanpa kunci; sesudah baris terkunci keadaan akhir dinilai
    # ulang (putaran 298: dua PATCH bersamaan tidak menilai
    # final dari potret basi), dan bila baris terkunci ternyata
    # default padahal kunci advisory belum diambil (PATCH lain
    # memasang default di tengah), transaksi diulang dari awal
    # supaya urutan kunci advisory -> baris tidak pernah
    # terbalik.
    row = None
    for _attempt in range(3):
        peek = await db.scalar(
            select(VoipProfile).where(VoipProfile.id == profile_id)
            .execution_options(populate_existing=True))
        if peek is None:
            raise NotFoundError("VoIP profile not found")
        advisory_held = False
        if values.get("is_default", peek.is_default):
            await _lock_voip_default(db)
            advisory_held = True
        row = await _get_master_for_update(db, VoipProfile, profile_id)
        if row is None:
            raise NotFoundError("VoIP profile not found")
        if values.get("is_default", row.is_default) and not advisory_held:
            await db.rollback()
            await db.refresh(user)
            continue
        break
    else:
        raise ConflictError(
            "VoIP profile changed concurrently; retry the update")
    await _check_olt_scope(db, row.olt_id, user)
    if "olt_id" in values:
        await _check_olt_scope(db, values["olt_id"], user)
    if "codecs" in values and not values["codecs"]:
        raise ValidationAppError("Select at least one codec")
    changed = effective_changes(row, values)
    if not changed:
        return _voip_out(row)
    final_default = values.get("is_default", row.is_default)
    final_olt = values.get("olt_id", row.olt_id)
    if final_default:
        await _clear_other_voip_defaults(db, final_olt, row.id)
    for key, value in changed.items():
        setattr(row, key, value)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError(_master_conflict_message(exc, "VoIP profile name already in use")) from exc
        raise
    await log_activity(db, action="voip_profile.update", entity_type="voip_profile",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name, "changed": sorted(changed)})
    await db.commit()
    return _voip_out(row)


async def delete_voip_profile(db: AsyncSession, profile_id: int, user: User) -> None:
    require_manager(user)
    profile_id = payload_id(profile_id, "profile_id")
    row = await _get_master_for_update(db, VoipProfile, profile_id)
    if row is None:
        raise NotFoundError("VoIP profile not found")
    await _check_master_write(db, row.olt_id, user, allow_deleted_cleanup=True)
    await log_activity(db, action="voip_profile.delete", entity_type="voip_profile",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name})
    await db.delete(row)
    await db.commit()
