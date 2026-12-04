"""Master jaringan (pool IP, ACL remote, profil VoIP) untuk UI prototipe.

Pemakaian pool dihitung dari IP nyata ONU (wan_ip_address untuk pool WAN,
ip_address untuk pool management) yang berada di dalam CIDR pool, dibatasi
scope OLT pengguna. IP bebas berikutnya adalah alamat host pertama yang
belum dipakai ONU mana pun dalam scope dan bukan gateway pool.
"""

import ipaddress

from sqlalchemy import select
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
from app.core.rbac import SUPERADMIN, scope_olt_ids
from app.models.network_masters import IpPool, RemoteAcl, VoipProfile
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.user import User
from app.repositories.activity_log_repo import log_activity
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
    check_gateway_in_cidr,
)


def _master_conflict_message(exc: IntegrityError, name_message: str) -> str:
    """Pesan 409 per constraint (A3): bentrok default VoIP bukan
    bentrok nama."""
    from app.core.exceptions import integrity_constraint

    constraint = integrity_constraint(exc) or ""
    if "voip_default" in constraint:
        return "Profil VoIP default sudah ada untuk cakupan ini"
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
        olt = await db.get(Olt, olt_id)
        if olt is not None and olt.deleted_at is not None:
            if user.role not in (SUPERADMIN, "admin"):
                raise ForbiddenError("Hanya manager yang bisa menghapus master OLT terhapus")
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
                    raise NotFoundError("OLT tidak ditemukan")
            return
    await _check_olt_scope(db, olt_id, user)


async def _check_olt_scope(db: AsyncSession, olt_id: int | None, user: User) -> None:
    """Cek tulis master jaringan terhadap cakupan OLT pemanggil.

    `scope_olt_ids` mengembalikan subquery Select (bukan himpunan id), jadi
    keanggotaan dicek lewat query keberadaan, bukan operator `in` Python
    (yang melempar TypeError dan membuat semua tulis ber-olt_id Admin
    berakhir 500). Baris global (olt_id NULL) berlaku untuk semua OLT:
    hanya Superadmin yang boleh menulisnya, sejalan katalog global ONU
    Types (PRD 3.7: Admin mengelola OLT miliknya)."""
    if olt_id is None:
        if user.role != SUPERADMIN:
            raise ForbiddenError("Baris global hanya bisa diubah Superadmin")
        return
    # Keberadaan + belum terhapus dicek untuk SEMUA peran: sebelumnya
    # Superadmin (scope None) lolos tanpa cek, sehingga olt_id tak
    # dikenal meledak FK 409 generik dan OLT ter-soft-delete bisa
    # diikat master baru. Scope subquery juga tidak memfilter
    # deleted_at, jadi filter itu eksplisit di sini.
    stmt = select(Olt.id).where(Olt.id == olt_id, Olt.deleted_at.is_(None))
    scope = scope_olt_ids(user)
    if scope is not None:
        stmt = stmt.where(Olt.id.in_(scope))
    found = await db.scalar(stmt)
    if found is None:
        raise NotFoundError("OLT tidak ditemukan")


async def _onu_ip_rows(db: AsyncSession, kind: str, user: User) -> list[tuple[int, str]]:
    """(olt_id, ip) semua ONU aktif dalam scope untuk satu jenis pool.

    Daftar pool memakai baris ini sekali per jenis, bukan satu pemindaian
    tabel onus per pool seperti sebelumnya."""
    column = Onu.wan_ip_address if kind == "wan" else Onu.ip_address
    stmt = select(Onu.olt_id, column).where(
        Onu.deleted_at.is_(None), column.is_not(None))
    scope = scope_olt_ids(user)
    if scope is not None:
        stmt = stmt.where(Onu.olt_id.in_(scope))
    return [(olt_id, str(value)) for olt_id, value in await db.execute(stmt)]


def _used_from_rows(pool: IpPool, rows: list[tuple[int, str]]) -> set[ipaddress.IPv4Address]:
    network = ipaddress.ip_network(str(pool.cidr), strict=False)
    used: set[ipaddress.IPv4Address] = set()
    for olt_id, value in rows:
        if pool.olt_id is not None and olt_id != pool.olt_id:
            continue
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            continue
        if isinstance(ip, ipaddress.IPv4Address) and ip in network:
            used.add(ip)
    return used


async def _used_ips(db: AsyncSession, pool: IpPool, user: User) -> set[ipaddress.IPv4Address]:
    return _used_from_rows(pool, await _onu_ip_rows(db, pool.kind, user))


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


def _pool_out(pool: IpPool, used: set[ipaddress.IPv4Address]) -> IpPoolOut:
    network = ipaddress.ip_network(str(pool.cidr), strict=False)
    total = max(network.num_addresses - 2, 0) if network.prefixlen < 31 else network.num_addresses
    gateway = None
    if pool.gateway:
        try:
            gateway = ipaddress.ip_address(pool.gateway)
        except ValueError:
            gateway = None
    gateway = gateway if isinstance(gateway, ipaddress.IPv4Address) else None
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
        id=pool.id, name=pool.name, cidr=str(pool.cidr), kind=pool.kind,
        olt_id=pool.olt_id, gateway=pool.gateway, note=pool.note,
        total_addresses=total, used_addresses=len(used_hosts),
        free_addresses=max(total - len(occupied), 0), next_free_ip=next_free)


async def _validate_list_olt(db: AsyncSession, olt_id: int | None, user: User) -> None:
    """olt_id eksplisit pada daftar wajib OLT nyata, belum terhapus,
    dalam scope: tanpa ini daftar menjawab kosong untuk OLT hantu
    seolah tidak ada master (A1)."""
    if olt_id is None:
        return
    stmt = select(Olt.id).where(Olt.id == olt_id, Olt.deleted_at.is_(None))
    scope = scope_olt_ids(user)
    if scope is not None:
        stmt = stmt.where(Olt.id.in_(scope))
    if await db.scalar(stmt) is None:
        raise NotFoundError("OLT tidak ditemukan")


async def list_ip_pools(db: AsyncSession, user: User, olt_id: int | None = None) -> list[IpPoolOut]:
    await _validate_list_olt(db, olt_id, user)
    stmt = _scope_filter(select(IpPool).order_by(IpPool.name), IpPool, user)
    if olt_id is not None:
        stmt = stmt.where((IpPool.olt_id.is_(None)) | (IpPool.olt_id == olt_id))
    pools = list((await db.execute(stmt)).scalars().all())
    rows_by_kind = {kind: await _onu_ip_rows(db, kind, user)
                    for kind in {p.kind for p in pools}}
    return [_pool_out(pool, _used_from_rows(pool, rows_by_kind[pool.kind]))
            for pool in pools]


async def create_ip_pool(db: AsyncSession, body: IpPoolIn, user: User) -> IpPoolOut:
    await _check_olt_scope(db, body.olt_id, user)
    pool = IpPool(**body.model_dump())
    db.add(pool)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("Nama pool sudah dipakai") from exc
        raise
    await log_activity(db, action="ip_pool.create", entity_type="ip_pool",
                       entity_id=str(pool.id), success=True, user_id=user.id,
                       olt_id=pool.olt_id, after={"name": pool.name, "cidr": str(pool.cidr)})
    await db.commit()
    return _pool_out(pool, await _used_ips(db, pool, user))


async def update_ip_pool(db: AsyncSession, pool_id: int, body: IpPoolPatch, user: User) -> IpPoolOut:
    pool = await db.get(IpPool, pool_id)
    if pool is None:
        raise NotFoundError("Pool IP tidak ditemukan")
    await _check_olt_scope(db, pool.olt_id, user)
    values = body.model_dump(exclude_unset=True)
    if "olt_id" in values:
        await _check_olt_scope(db, values["olt_id"], user)
    # Keadaan akhir (lama + patch) harus tetap sah: gateway di dalam CIDR.
    try:
        check_gateway_in_cidr(values.get("cidr", str(pool.cidr)),
                              values.get("gateway", pool.gateway))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    changed = effective_changes(pool, values)
    if not changed:
        return _pool_out(pool, await _used_ips(db, pool, user))
    for key, value in changed.items():
        setattr(pool, key, value)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("Nama pool sudah dipakai") from exc
        raise
    await log_activity(db, action="ip_pool.update", entity_type="ip_pool",
                       entity_id=str(pool.id), success=True, user_id=user.id,
                       olt_id=pool.olt_id, after={"name": pool.name, "changed": sorted(changed)})
    await db.commit()
    return _pool_out(pool, await _used_ips(db, pool, user))


async def delete_ip_pool(db: AsyncSession, pool_id: int, user: User) -> None:
    pool = await db.get(IpPool, pool_id)
    if pool is None:
        raise NotFoundError("Pool IP tidak ditemukan")
    await _check_master_write(db, pool.olt_id, user, allow_deleted_cleanup=True)
    await log_activity(db, action="ip_pool.delete", entity_type="ip_pool",
                       entity_id=str(pool.id), success=True, user_id=user.id,
                       olt_id=pool.olt_id, after={"name": pool.name})
    await db.delete(pool)
    await db.commit()


async def list_acls(db: AsyncSession, user: User, olt_id: int | None = None) -> list[RemoteAclOut]:
    await _validate_list_olt(db, olt_id, user)
    stmt = _scope_filter(select(RemoteAcl).order_by(RemoteAcl.name), RemoteAcl, user)
    if olt_id is not None:
        stmt = stmt.where((RemoteAcl.olt_id.is_(None)) | (RemoteAcl.olt_id == olt_id))
    rows = list((await db.execute(stmt)).scalars().all())
    return [RemoteAclOut(id=r.id, name=r.name, cidr=str(r.cidr), purpose=r.purpose,
                         olt_id=r.olt_id, note=r.note) for r in rows]


async def create_acl(db: AsyncSession, body: RemoteAclIn, user: User) -> RemoteAclOut:
    await _check_olt_scope(db, body.olt_id, user)
    row = RemoteAcl(**body.model_dump())
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("Nama ACL sudah dipakai") from exc
        raise
    await log_activity(db, action="remote_acl.create", entity_type="remote_acl",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name, "cidr": str(row.cidr)})
    await db.commit()
    return RemoteAclOut(id=row.id, name=row.name, cidr=str(row.cidr), purpose=row.purpose,
                        olt_id=row.olt_id, note=row.note)


async def update_acl(db: AsyncSession, acl_id: int, body: RemoteAclPatch, user: User) -> RemoteAclOut:
    row = await db.get(RemoteAcl, acl_id)
    if row is None:
        raise NotFoundError("ACL tidak ditemukan")
    await _check_olt_scope(db, row.olt_id, user)
    values = body.model_dump(exclude_unset=True)
    if "olt_id" in values:
        await _check_olt_scope(db, values["olt_id"], user)
    changed = effective_changes(row, values)
    if not changed:
        return RemoteAclOut(id=row.id, name=row.name, cidr=str(row.cidr), purpose=row.purpose,
                            olt_id=row.olt_id, note=row.note)
    for key, value in changed.items():
        setattr(row, key, value)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError("Nama ACL sudah dipakai") from exc
        raise
    await log_activity(db, action="remote_acl.update", entity_type="remote_acl",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name, "changed": sorted(changed)})
    await db.commit()
    return RemoteAclOut(id=row.id, name=row.name, cidr=str(row.cidr), purpose=row.purpose,
                        olt_id=row.olt_id, note=row.note)


async def delete_acl(db: AsyncSession, acl_id: int, user: User) -> None:
    row = await db.get(RemoteAcl, acl_id)
    if row is None:
        raise NotFoundError("ACL tidak ditemukan")
    await _check_master_write(db, row.olt_id, user, allow_deleted_cleanup=True)
    await log_activity(db, action="remote_acl.delete", entity_type="remote_acl",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name})
    await db.delete(row)
    await db.commit()


async def list_voip_profiles(db: AsyncSession, user: User, olt_id: int | None = None) -> list[VoipProfileOut]:
    await _validate_list_olt(db, olt_id, user)
    stmt = _scope_filter(select(VoipProfile).order_by(VoipProfile.name), VoipProfile, user)
    if olt_id is not None:
        stmt = stmt.where((VoipProfile.olt_id.is_(None)) | (VoipProfile.olt_id == olt_id))
    rows = list((await db.execute(stmt)).scalars().all())
    return [VoipProfileOut(id=r.id, name=r.name, sip_server=r.sip_server, sip_port=r.sip_port,
                           codecs=list(r.codecs or []), olt_id=r.olt_id,
                           is_default=r.is_default, note=r.note) for r in rows]


async def _clear_other_voip_defaults(db: AsyncSession, olt_id: int | None,
                                     keep_id: int | None) -> None:
    """Satu is_default per scope (per OLT, atau global): matikan default
    lain dalam transaksi yang sama. Indeks parsial unik di DB menjadi
    penjaga balapan."""
    from sqlalchemy import update

    stmt = update(VoipProfile).where(VoipProfile.is_default.is_(True))
    stmt = stmt.where(VoipProfile.olt_id.is_(None)) if olt_id is None \
        else stmt.where(VoipProfile.olt_id == olt_id)
    if keep_id is not None:
        stmt = stmt.where(VoipProfile.id != keep_id)
    await db.execute(stmt.values(is_default=False))


async def create_voip_profile(db: AsyncSession, body: VoipProfileIn, user: User) -> VoipProfileOut:
    await _check_olt_scope(db, body.olt_id, user)
    if not body.codecs:
        raise ValidationAppError("Pilih minimal satu codec")
    if body.is_default:
        await _clear_other_voip_defaults(db, body.olt_id, None)
    row = VoipProfile(**body.model_dump())
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ConflictError(_master_conflict_message(exc, "Nama profil VoIP sudah dipakai")) from exc
        raise
    await log_activity(db, action="voip_profile.create", entity_type="voip_profile",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name})
    await db.commit()
    return VoipProfileOut(id=row.id, name=row.name, sip_server=row.sip_server,
                          sip_port=row.sip_port, codecs=list(row.codecs or []),
                          olt_id=row.olt_id, is_default=row.is_default, note=row.note)


async def update_voip_profile(db: AsyncSession, profile_id: int, body: VoipProfilePatch,
                              user: User) -> VoipProfileOut:
    row = await db.get(VoipProfile, profile_id)
    if row is None:
        raise NotFoundError("Profil VoIP tidak ditemukan")
    await _check_olt_scope(db, row.olt_id, user)
    values = body.model_dump(exclude_unset=True)
    if "olt_id" in values:
        await _check_olt_scope(db, values["olt_id"], user)
    if "codecs" in values and not values["codecs"]:
        raise ValidationAppError("Pilih minimal satu codec")
    changed = effective_changes(row, values)
    if not changed:
        return VoipProfileOut(id=row.id, name=row.name, sip_server=row.sip_server,
                              sip_port=row.sip_port, codecs=list(row.codecs or []),
                              olt_id=row.olt_id, is_default=row.is_default, note=row.note)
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
            raise ConflictError(_master_conflict_message(exc, "Nama profil VoIP sudah dipakai")) from exc
        raise
    await log_activity(db, action="voip_profile.update", entity_type="voip_profile",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name, "changed": sorted(changed)})
    await db.commit()
    return VoipProfileOut(id=row.id, name=row.name, sip_server=row.sip_server,
                          sip_port=row.sip_port, codecs=list(row.codecs or []),
                          olt_id=row.olt_id, is_default=row.is_default, note=row.note)


async def delete_voip_profile(db: AsyncSession, profile_id: int, user: User) -> None:
    row = await db.get(VoipProfile, profile_id)
    if row is None:
        raise NotFoundError("Profil VoIP tidak ditemukan")
    await _check_master_write(db, row.olt_id, user, allow_deleted_cleanup=True)
    await log_activity(db, action="voip_profile.delete", entity_type="voip_profile",
                       entity_id=str(row.id), success=True, user_id=user.id,
                       olt_id=row.olt_id, after={"name": row.name})
    await db.delete(row)
    await db.commit()
