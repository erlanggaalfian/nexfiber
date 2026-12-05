"""Fitur VPN Tunnels: OpenVPN untuk MikroTik lokasi pelanggan
(diadaptasi dari SmartOLT vpn-tunnels.php + api-vpn-script.php).

Perbaikan atas SmartOLT yang disengaja:
- status disinkronkan per CN sertifikat (SmartOLT memetakan menurut
  urutan baris sehingga status bisa menempel ke tunnel yang salah);
- password tersimpan terenkripsi Fernet (SmartOLT plaintext);
- operasi root (CCD, ip route, chap-secrets, sertifikat) lewat helper
  sudo bervalidasi, argumen subprocess berbentuk daftar (tanpa shell).

Sertifikat dan skrip .rsc diunduh MikroTik dengan token di URL
(kebutuhan /tool fetch); token dibandingkan constant-time dan hanya
memberi akses unduh berkas tunnel yang diminta.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import hashlib
import hmac
import ipaddress
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.exceptions import (
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    integrity_constraint,
    is_unique_violation,
)
from app.core.security import decrypt_credential, decrypt_secret, encrypt_secret
from app.models.setting import Setting
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.repositories.activity_log_repo import log_activity

logger = logging.getLogger(__name__)

SETTING_KEY = "vpn"
# server_host = host publik OpenVPN yang dihubungi MikroTik; operator
# mengisinya di pengaturan VPN (kosong = belum diatur).
DEFAULTS = {"enabled": True, "server_host": "",
            "port": 1194, "subnet": "10.198.198.0/24"}

STATUS_LOG = Path("/var/log/openvpn/openvpn-status.log")
CERT_DIR = Path("/opt/genieacs/certs")
CA_FILE = "ca-Erlangga-SmartOLT.crt"
HELPER = "/usr/local/bin/nexfiber-vpn-helper"
CERT_SCRIPT = "/opt/openvpn-ca/gen-client-cert.sh"

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


async def get_settings(db: AsyncSession) -> dict:
    row = await db.get(Setting, SETTING_KEY)
    value = dict(DEFAULTS)
    if row is not None and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items()
                      if k in DEFAULTS or k == "api_token_enc"})
    return value


_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)"
    r"(\.[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")


def validate_settings(value: dict) -> dict:
    """Validasi pengaturan VPN sebelum disimpan.

    server_host mengalir apa adanya ke skrip .rsc MikroTik
    (connect-to= dan URL unduh sertifikat): spasi, tanda kutip,
    atau skema URL di dalamnya merusak skrip atau menyisipkan
    perintah. Subnet harus CIDR IPv4 sah dan disimpan ternormalisasi.
    Host kosong sah (belum diatur; endpoint skrip menolak jujur).
    """
    out = dict(value)
    host = str(out.get("server_host") or "").strip()
    if host:
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            if not _HOSTNAME_RE.match(host):
                raise ValidationAppError(
                    "Host publik VPN harus nama host atau alamat IPv4 "
                    "tanpa skema, spasi, atau tanda kutip")
    out["server_host"] = host
    subnet = str(out.get("subnet") or "").strip()
    try:
        out["subnet"] = str(ipaddress.IPv4Network(subnet, strict=False))
    except ValueError:
        raise ValidationAppError(
            f"Subnet VPN tidak valid (butuh CIDR IPv4): {subnet}")
    return out


async def save_settings(db: AsyncSession, value: dict, user_id: int | None) -> None:
    row = await db.get(Setting, SETTING_KEY)
    if row is None:
        db.add(Setting(key=SETTING_KEY, value=value,
                       description="VPN OpenVPN", updated_by=user_id))
    else:
        row.value = value
        row.updated_by = user_id


async def api_token(db: AsyncSession, cfg: dict | None = None) -> str:
    """Token unduh MikroTik; dibuat sekali lalu tersimpan terenkripsi.

    cfg boleh dipasok pemanggil yang baru saja membaca pengaturan
    (skrip MikroTik membaca pengaturan untuk host/port lalu butuh
    dua token turunan): tanpa pasokan ini baris pengaturan yang
    sama dibaca tiga kali per unduhan skrip (putaran 57).
    """
    if cfg is None:
        cfg = await get_settings(db)
    enc = cfg.get("api_token_enc")
    if enc:
        try:
            return decrypt_secret(base64.b64decode(enc))
        except Exception:
            pass
    token = secrets.token_urlsafe(32)
    cfg["api_token_enc"] = base64.b64encode(encrypt_secret(token)).decode()
    await save_settings(db, cfg, None)
    await db.commit()
    return token


def _derive_token(master: str, scope: str) -> str:
    return hmac.new(master.encode(), f"vpn-download:{scope}".encode(),
                    hashlib.sha256).hexdigest()[:48]


async def tunnel_token(db: AsyncSession, username: str,
                       cfg: dict | None = None) -> str:
    """Token unduh terikat satu tunnel (putaran 28).

    Token global lama membuka berkas semua tunnel: satu skrip .rsc
    yang bocor memberi .key dan skrip berisi password tunnel lain.
    Token kini turunan HMAC dari token induk tersimpan, diikat ke
    username tunnel; token induk sendiri tidak pernah keluar.
    Scope berawalan "tunnel:" memisahkan domainnya dari token CA:
    username "ca" yang sah tidak boleh menghasilkan token yang
    sama dengan token CA yang tertanam di setiap skrip .rsc.
    """
    return _derive_token(await api_token(db, cfg), f"tunnel:{username.lower()}")


async def ca_token(db: AsyncSession, cfg: dict | None = None) -> str:
    """Token unduh CA: berkas publik, tetapi endpoint tetap bertoken."""
    return _derive_token(await api_token(db, cfg), "ca")


async def token_ok_tunnel(db: AsyncSession, tunnel_id: int,
                          given: str | None) -> bool:
    if not given:
        return False
    t = await db.get(VpnTunnel, tunnel_id)
    if t is None:
        return False
    return hmac.compare_digest(given, await tunnel_token(db, t.username))


async def token_ok_cert(db: AsyncSession, filename: str,
                        given: str | None) -> bool:
    """Token cocok dengan berkas yang diminta: CA memakai token CA,
    crt/key memakai token tunnel pemilik berkas itu."""
    if not given:
        return False
    if filename == CA_FILE:
        return hmac.compare_digest(given, await ca_token(db))
    m = re.match(r"^([A-Za-z0-9_-]{1,64})\.(crt|key)$", filename)
    if not m:
        return False
    return hmac.compare_digest(
        given, await tunnel_token(db, m.group(1)))


def _counter_value(token: str) -> int | None:
    """Penghitung byte status log -> int, atau None bila tidak sah.

    str.isdigit() menerima digit Unicode non-desimal (mis. '²')
    yang ditolak int() dengan ValueError, dan token ribuan digit
    melewati batas konversi int Python: keduanya meledakkan
    parse_status_log dan menggagalkan sinkron VPN seluruh tunnel
    hanya karena satu baris log rusak. Token sah adalah digit
    ASCII pendek (penghitung byte OpenVPN berorde uint64)."""
    if token.isascii() and token.isdigit() and len(token) <= 20:
        return int(token)
    return None


def parse_status_log(text: str) -> dict[str, dict]:
    """status-version 2 -> {CN: {client_ip, tunnel_ip, bytes_in, bytes_out}}."""
    clients: dict[str, dict] = {}
    routing: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(",")
        if parts[0] == "CLIENT_LIST" and len(parts) >= 6 and parts[1] != "Common Name":
            cn = parts[1]
            clients[cn] = {
                "client_ip": parts[2].rsplit(":", 1)[0],
                "tunnel_ip": parts[3] or None,
                "bytes_in": _counter_value(parts[5]),
                "bytes_out": _counter_value(parts[6]) if len(parts) > 6 else None,
            }
        elif parts[0] == "ROUTING_TABLE" and len(parts) >= 3 and parts[1] != "Virtual Address":
            routing[parts[2]] = parts[1]
    for cn, info in clients.items():
        if not info["tunnel_ip"]:
            info["tunnel_ip"] = routing.get(cn)
    return clients


async def _run(args: list[str], *, stdin: str | None = None,
               timeout: float = 30.0) -> None:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        _out, err = await asyncio.wait_for(
            proc.communicate(stdin.encode() if stdin is not None else None),
            timeout=timeout)
    except TimeoutError:
        # Helper menggantung (mis. sudo menunggu kata sandi) tidak
        # boleh menghentikan sinkron VPN berkala tanpa batas.
        proc.kill()
        await proc.wait()
        raise DriverError(
            f"Perintah VPN melewati batas {int(timeout)} detik: "
            f"{args[1] if len(args) > 1 else args[0]}") from None
    if proc.returncode != 0:
        raise DriverError(
            f"Perintah VPN gagal ({args[1] if len(args) > 1 else args[0]}): "
            f"{err.decode(errors='replace').strip()[:200]}")


def _ccd_content(routes: list[str]) -> str:
    lines = []
    for rt in routes:
        net = ipaddress.IPv4Network(rt, strict=False)
        lines.append(f"iroute {net.network_address} {net.netmask}")
    return "\n".join(lines) + ("\n" if lines else "")


async def _apply_routes(tunnel: VpnTunnel, *, remove: bool = False) -> None:
    if not tunnel.tunnel_ip:
        return
    for rt in tunnel.routes or []:
        await _run(["sudo", HELPER, "route", "del" if remove else "replace",
                    rt, tunnel.tunnel_ip])


async def _sync_chap_secrets(db: AsyncSession) -> None:
    rows = (await db.execute(select(VpnTunnel))).scalars().all()
    lines = ["# Auto-generated by Nexfiber — do not edit manually",
             "# client    server    secret    IP addresses"]
    for t in rows:
        lines.append(
            f"{t.username}    l2tp-server    {decrypt_credential(t.password_enc, 'Kata sandi tunnel VPN')}    *")
    await _run(["sudo", HELPER, "chap-sync"], stdin="\n".join(lines) + "\n")


async def sync_status(db: AsyncSession, *, apply_routes: bool = True) -> dict:
    """Sinkronkan status dari status log OpenVPN per CN; terapkan routes.

    Status log tidak terbaca (berkas hilang / izin) BUKAN bukti nol
    klien: keadaan terakhir di DB dipertahankan apa adanya dan tidak
    ada route yang dicabut, hasil ditandai status_log_readable False.
    Log terbaca tetapi kosong dari klien tetap berarti semua putus."""
    tunnels = (await db.execute(select(VpnTunnel))).scalars().all()
    try:
        text = STATUS_LOG.read_text(errors="replace")
    except OSError:
        connected = sum(1 for t in tunnels if t.status == "connected")
        return {"total": len(tunnels), "connected": connected,
                "disconnected": len(tunnels) - connected,
                "status_log_readable": False}
    live = parse_status_log(text)
    now = datetime.now(UTC)
    connected = 0
    route_failures: list[str] = []
    for t in tunnels:
        info = live.get(t.username)
        # Isolasi per tunnel: kegagalan helper satu tunnel tidak
        # boleh menghentikan sinkron tunnel lain pada siklus ini.
        try:
            if info:
                t.status = "connected"
                t.client_ip = info["client_ip"]
                t.tunnel_ip = info["tunnel_ip"]
                t.last_seen_at = now
                connected += 1
                if apply_routes:
                    # Rekonsiliasi tiap siklus, bukan hanya saat
                    # status/IP berubah: divergensi route/CCD akibat
                    # kegagalan helper di tengah update/delete sembuh
                    # sendiri di siklus berikutnya. route replace dan
                    # ccd-write idempoten.
                    await _apply_routes(t)
                    await _run(["sudo", HELPER, "ccd-write", t.username],
                               stdin=_ccd_content(list(t.routes or [])))
            elif t.status == "connected":
                if apply_routes:
                    await _apply_routes(t, remove=True)
                t.status = "disconnected"
                t.client_ip = None
                t.tunnel_ip = None
        except Exception:
            logger.warning("sinkron VPN gagal untuk tunnel %s",
                           t.username, exc_info=True)
            route_failures.append(t.username)
    await db.commit()
    if apply_routes:
        # chap-secrets ikut direkonsiliasi dari DB tiap siklus:
        # kegagalan chap-sync di tengah update/delete tidak lagi
        # meninggalkan password basi tanpa batas waktu.
        try:
            await _sync_chap_secrets(db)
        except Exception:
            logger.warning("chap-sync VPN gagal", exc_info=True)
            route_failures.append("chap-sync")
    return {"total": len(tunnels), "connected": connected,
            "disconnected": len(tunnels) - connected,
            "status_log_readable": True,
            "route_failures": route_failures}


def _validate_username(username: str) -> str:
    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        raise ValidationAppError(
            "Username VPN hanya huruf, angka, strip, dan garis bawah (maks 64)")
    return username


def _validate_routes(routes) -> list[str]:
    out: list[str] = []
    for rt in routes or []:
        rt = str(rt).strip()
        if not rt:
            continue
        try:
            net = ipaddress.IPv4Network(rt, strict=False)
        except ValueError:
            raise ValidationAppError(f"Route tidak valid (butuh CIDR IPv4): {rt}")
        out.append(str(net))
    if len(out) > 32:
        raise ValidationAppError("Maksimal 32 route per tunnel")
    return sorted(set(out))


def _route_networks(routes) -> list[ipaddress.IPv4Network]:
    """Route tersimpan -> jaringan; entri rusak dilewati (data lama
    tidak boleh membuat pemeriksaan overlap meledak 500)."""
    nets = []
    for rt in routes or []:
        try:
            nets.append(ipaddress.IPv4Network(str(rt), strict=False))
        except ValueError:
            continue
    return nets


async def _check_route_overlaps(db: AsyncSession, routes: list[str], *,
                                exclude_tunnel_id: int | None = None) -> None:
    """Route tunnel tidak boleh bertabrakan dengan tunnel lain/subnet VPN.

    iroute OpenVPN untuk jaringan yang sama dari dua klien membuat
    kepemilikan route berpindah ke klien yang terakhir tersambung,
    dan route kernel `replace` per tunnel menimpa route tunnel
    lain: trafik ke jaringan itu pergi ke MikroTik yang salah
    tanpa galat apa pun. Route yang menelan subnet tunnel sendiri
    (termasuk 0.0.0.0/0) sama destruktifnya. Keduanya ditolak di
    pintu masuk, bukan ditemukan dari trafik yang salah arah."""
    nets = _route_networks(routes)
    if not nets:
        return
    cfg = await get_settings(db)
    try:
        subnet = ipaddress.IPv4Network(str(cfg.get("subnet") or ""), strict=False)
    except ValueError:
        subnet = None
    for net in nets:
        if net.prefixlen == 0:
            raise ValidationAppError(
                "Route 0.0.0.0/0 tidak boleh: route tunnel harus "
                "jaringan spesifik di belakang MikroTik")
        if subnet is not None and net.overlaps(subnet):
            raise ValidationAppError(
                f"Route {net} tumpang tindih subnet VPN {subnet}")
    rows = (await db.execute(
        select(VpnTunnel.id, VpnTunnel.username, VpnTunnel.routes))).all()
    for tunnel_id, username, other_routes in rows:
        if exclude_tunnel_id is not None and tunnel_id == exclude_tunnel_id:
            continue
        for other in _route_networks(other_routes):
            for net in nets:
                if net.overlaps(other):
                    raise ConflictError(
                        f"Route {net} tumpang tindih route tunnel "
                        f"{username} ({other})")


async def check_subnet_against_routes(db: AsyncSession, subnet: str) -> None:
    """Subnet VPN baru tidak boleh menelan route tunnel yang ada.

    Kebalikan _check_route_overlaps untuk jalur pengaturan: subnet
    yang diganti menjadi jaringan route tunnel membuat alamat
    tunnel klien bertabrakan dengan jaringan di belakang MikroTik
    itu. Ditolak 422 dengan nama tunnel-nya."""
    try:
        net = ipaddress.IPv4Network(subnet, strict=False)
    except ValueError:
        return  # bentuk subnet sudah divalidasi validate_settings
    rows = (await db.execute(
        select(VpnTunnel.username, VpnTunnel.routes))).all()
    for username, routes in rows:
        for other in _route_networks(routes):
            if net.overlaps(other):
                raise ValidationAppError(
                    f"Subnet VPN {net} tumpang tindih route tunnel "
                    f"{username} ({other})")


def _out(t: VpnTunnel, live: dict | None = None, *, log_readable: bool = False) -> dict:
    info = (live or {}).get(t.username)
    # Overlay baca dari status log: daftar menampilkan keadaan live
    # tanpa menulis apa pun. Log tidak terbaca bukan bukti nol
    # klien, jadi keadaan DB ditampilkan apa adanya. Pemanggil
    # tanpa bacaan log (hasil create/update) memakai keadaan DB.
    if log_readable:
        status = "connected" if info else "disconnected"
        client_ip = info.get("client_ip") if info else None
        tunnel_ip = info.get("tunnel_ip") if info else None
    else:
        status, client_ip, tunnel_ip = t.status, t.client_ip, t.tunnel_ip
    return {
        "id": t.id, "username": t.username, "routes": list(t.routes or []),
        "status": status, "client_ip": client_ip,
        "tunnel_ip": tunnel_ip, "last_seen_at": t.last_seen_at,
        "cert_issued_at": t.cert_issued_at,
        "bytes_in": info.get("bytes_in") if info else None,
        "bytes_out": info.get("bytes_out") if info else None,
        "created_at": t.created_at, "updated_at": t.updated_at,
    }


async def list_tunnels(db: AsyncSession) -> dict:
    """Daftar tunnel murni baca.

    Penulis status dan route satu-satunya adalah scheduler semenit
    dan endpoint sinkron eksplisit; GET ini hanya meng-overlay
    status log yang dibacanya sendiri, tanpa commit dan tanpa
    helper sudo.
    """
    cfg = await get_settings(db)
    try:
        live = parse_status_log(STATUS_LOG.read_text(errors="replace"))
        log_readable = True
    except OSError:
        live = {}
        log_readable = False
    # Hanya kolom yang dibaca _out: entitas penuh ikut menarik
    # password_enc tiap tunnel pada tiap muat daftar, padahal
    # daftar tidak pernah menampilkannya (putaran 57).
    tunnels = (await db.execute(
        select(VpnTunnel)
        .options(load_only(
            VpnTunnel.username, VpnTunnel.routes, VpnTunnel.status,
            VpnTunnel.client_ip, VpnTunnel.tunnel_ip,
            VpnTunnel.last_seen_at, VpnTunnel.cert_issued_at,
            VpnTunnel.created_at, VpnTunnel.updated_at))
        .order_by(VpnTunnel.username))).scalars().all()
    outs = [_out(t, live, log_readable=log_readable) for t in tunnels]
    connected = sum(1 for o in outs if o["status"] == "connected")
    return {
        "subnet": cfg["subnet"], "server_host": cfg["server_host"],
        "port": cfg["port"], "enabled": cfg["enabled"],
        "total": len(tunnels), "connected": connected,
        "disconnected": len(tunnels) - connected,
        "status_log_readable": log_readable,
        "tunnels": outs,
    }


async def _ensure_cert(username: str) -> bool:
    if (CERT_DIR / f"{username}.crt").exists():
        return False
    await _run(["sudo", CERT_SCRIPT, username], timeout=120.0)
    return True


async def create_tunnel(db: AsyncSession, body: dict, user: User) -> dict:
    username = _validate_username(body.get("username") or "")
    password = str(body.get("password") or "")
    if len(password) < 6:
        raise ValidationAppError("Password VPN minimal 6 karakter")
    if any(c.isspace() for c in password):
        raise ValidationAppError("Password VPN tidak boleh memuat spasi")
    routes = _validate_routes(body.get("routes"))
    exists = await db.scalar(
        select(VpnTunnel.id).where(func.lower(VpnTunnel.username) == username.lower()))
    if exists:
        raise ConflictError(f"Username VPN {username} sudah dipakai")
    # Overlap dicek sebelum baris/sertifikat/CCD apa pun dibuat:
    # penolakan di sini tidak meninggalkan efek eksternal yatim.
    await _check_route_overlaps(db, routes)
    t = VpnTunnel(username=username, password_enc=encrypt_secret(password),
                  routes=routes, created_by=user.id)
    db.add(t)
    try:
        await db.flush()
    except IntegrityError as exc:
        # Balapan dua pembuatan bersamaan ("Mikrotik-1" vs
        # "mikrotik-1"): keduanya lolos cek exists di atas, indeks
        # unik fungsional lower(username) menolak yang kedua di
        # flush. Itu konflik yang sama dengan cek exists, bukan
        # galat server 500.
        await db.rollback()
        constraint = integrity_constraint(exc) or ""
        if is_unique_violation(exc) and (
                "uq_vpn_tunnels_username" in constraint
                or "uq_vpn_tunnels_username" in str(getattr(exc, "orig", exc))):
            raise ConflictError(
                f"Username VPN {username} sudah dipakai") from exc
        raise
    # Sertifikat yang sudah ada sebelum percobaan ini (warisan
    # SmartOLT) bukan milik percobaan gagal dan tidak boleh ikut
    # dibersihkan; yang lahir di tengah percobaan harus dibersihkan
    # walau skrip sertifikat gagal sesudah menulis sebagian berkas.
    cert_existed = (CERT_DIR / f"{username}.crt").exists()
    issued = False
    try:
        issued = await _ensure_cert(username)
        if issued:
            t.cert_issued_at = datetime.now(UTC)
        await _run(["sudo", HELPER, "ccd-write", username],
                   stdin=_ccd_content(routes))
        await _sync_chap_secrets(db)
    except Exception:
        # Efek eksternal (cert/CCD/chap) tidak ikut rollback DB:
        # bersihkan supaya tidak ada akses VPN yatim tanpa baris
        # tunnel (putaran 25). Pembersihan best-effort, galat aslinya
        # yang diteruskan.
        await db.rollback()
        try:
            await _run(["sudo", HELPER, "ccd-delete", username])
        except Exception:
            pass
        if issued or not cert_existed:
            for ext in ("crt", "key"):
                try:
                    (CERT_DIR / f"{username}.{ext}").unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            await _sync_chap_secrets(db)
        except Exception:
            pass
        raise
    await log_activity(db, action="vpn.tunnel_create", entity_type="vpn_tunnel",
                       entity_id=str(t.id), success=True, user_id=user.id)
    await db.commit()
    return _out(t)


async def update_tunnel(db: AsyncSession, tunnel_id: int, body: dict,
                        user: User) -> dict:
    t = await db.get(VpnTunnel, tunnel_id)
    if t is None:
        raise NotFoundError(f"Tunnel VPN {tunnel_id} tidak ditemukan")
    old_routes = list(t.routes or [])
    if "routes" in body:
        # Validasi + overlap sebelum mutasi apa pun (termasuk
        # password): penolakan tidak meninggalkan perubahan pending
        # di sesi yang bisa ikut ter-commit jalur lain.
        new_validated = _validate_routes(body.get("routes"))
        await _check_route_overlaps(db, new_validated,
                                    exclude_tunnel_id=t.id)
    if body.get("password"):
        password = str(body["password"])
        if len(password) < 6 or any(c.isspace() for c in password):
            raise ValidationAppError("Password VPN minimal 6 karakter tanpa spasi")
        t.password_enc = encrypt_secret(password)
    if "routes" in body:
        t.routes = new_validated
    new_routes = list(t.routes or [])
    await db.flush()
    try:
        if t.status == "connected" and t.tunnel_ip:
            for rt in old_routes:
                if rt not in new_routes:
                    await _run(["sudo", HELPER, "route", "del", rt, t.tunnel_ip])
            await _apply_routes(t)
        await _run(["sudo", HELPER, "ccd-write", t.username],
                   stdin=_ccd_content(new_routes))
        await _sync_chap_secrets(db)
    except Exception:
        # Efek eksternal tidak ikut rollback DB: kembalikan route,
        # CCD, dan chap ke keadaan DB lama supaya kernel tidak
        # menyimpang dari baris tunnel. Rekonsiliasi sync_status
        # semenit adalah jaring pengaman terakhirnya.
        await db.rollback()
        t = await db.get(VpnTunnel, tunnel_id)
        if t is not None:
            try:
                if t.status == "connected" and t.tunnel_ip:
                    # Route baru yang sempat terpasang sebelum gagal
                    # harus dicabut eksplisit: sync_status hanya
                    # memasang route DB, tidak pernah mencabut route
                    # kernel yatim, jadi tanpa ini route menyimpang
                    # sampai tunnel putus.
                    for rt in new_routes:
                        if rt not in old_routes:
                            await _run(["sudo", HELPER, "route", "del",
                                        rt, t.tunnel_ip])
                    await _apply_routes(t)
                await _run(["sudo", HELPER, "ccd-write", t.username],
                           stdin=_ccd_content(list(t.routes or [])))
                await _sync_chap_secrets(db)
            except Exception:
                pass
        raise
    await log_activity(db, action="vpn.tunnel_update", entity_type="vpn_tunnel",
                       entity_id=str(t.id), success=True, user_id=user.id)
    await db.commit()
    return _out(t)


async def delete_tunnel(db: AsyncSession, tunnel_id: int, user: User) -> None:
    t = await db.get(VpnTunnel, tunnel_id)
    if t is None:
        raise NotFoundError(f"Tunnel VPN {tunnel_id} tidak ditemukan")
    username = t.username
    try:
        if t.status == "connected" and t.tunnel_ip:
            await _apply_routes(t, remove=True)
        await _run(["sudo", HELPER, "ccd-delete", username])
        await db.delete(t)
        await db.flush()
        await _sync_chap_secrets(db)
    except Exception:
        # Baris tunnel hidup lagi sesudah rollback: pasang kembali
        # route dan CCD-nya supaya DB dan kernel tidak menyimpang.
        await db.rollback()
        t = await db.get(VpnTunnel, tunnel_id)
        if t is not None:
            try:
                if t.status == "connected" and t.tunnel_ip:
                    await _apply_routes(t)
                await _run(["sudo", HELPER, "ccd-write", username],
                           stdin=_ccd_content(list(t.routes or [])))
                await _sync_chap_secrets(db)
            except Exception:
                pass
        raise
    await log_activity(db, action="vpn.tunnel_delete", entity_type="vpn_tunnel",
                       entity_id=str(tunnel_id), success=True, user_id=user.id)
    await db.commit()
    # Sertifikat ikut dihapus sesudah commit: username yang dibuat
    # ulang harus menerima pasangan kunci baru, bukan kunci privat
    # lama yang mungkin sudah tersalin ke MikroTik pelanggan.
    # Pencabutan CRL tetap butuh verb helper tersendiri.
    for ext in ("crt", "key"):
        try:
            (CERT_DIR / f"{username}.{ext}").unlink(missing_ok=True)
        except OSError:
            pass


def _rsc_quote(value: str) -> str:
    """Nilai string untuk skrip .rsc MikroTik, ter-quote dan ter-escape.

    Password tunnel sebelumnya diinterpolasi mentah tanpa quote:
    password berkarakter ';' memutus perintah ovpn-client menjadi
    perintah RouterOS lain, dan password berkarakter '"'/'$'/'\\'
    merusak skrip atau menyisipkan substitusi variabel. Di dalam
    string RouterOS, backslash, tanda kutip, dan '$' wajib
    di-escape. Karakter kontrol tidak punya bentuk aman di skrip
    satu baris: tolak jujur daripada menerbitkan skrip rusak."""
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValidationAppError(
            "Kata sandi tunnel VPN memuat karakter kontrol; "
            "ganti kata sandi tunnel sebelum mengunduh skrip")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"') \
        .replace("$", "\\$")
    return f'"{escaped}"'


async def mikrotik_script(db: AsyncSession, tunnel_id: int) -> tuple[str, str]:
    t = await db.get(VpnTunnel, tunnel_id)
    if t is None:
        raise NotFoundError(f"Tunnel VPN {tunnel_id} tidak ditemukan")
    await _ensure_cert(t.username)
    # Validasi ulang di titik pakai: baris pengaturan lama/manual
    # bisa memuat host/port yang tidak pernah melewati
    # validate_settings, dan keduanya mengalir ke skrip .rsc.
    # Pengaturan dibaca sekali: token tunnel dan token CA di bawah
    # diturunkan dari bacaan yang sama, bukan dua bacaan ulang.
    raw_cfg = await get_settings(db)
    cfg = validate_settings(raw_cfg)
    server = str(cfg["server_host"]).strip()
    if not server:
        raise ValidationAppError(
            "Host publik VPN belum diatur; isi di pengaturan VPN dulu")
    token = await tunnel_token(db, t.username, raw_cfg)
    ca_tok = await ca_token(db, raw_cfg)
    try:
        port = int(cfg["port"])
    except (TypeError, ValueError):
        raise ValidationAppError(
            "Port VPN di pengaturan tidak valid; periksa pengaturan VPN") from None
    if not 1 <= port <= 65535:
        raise ValidationAppError(
            "Port VPN di pengaturan tidak valid; periksa pengaturan VPN")
    password = decrypt_credential(t.password_enc, "Kata sandi tunnel VPN")
    cert_base = f"https://{server}/api/vpn-cert"
    rsc_name = f"setup-VPN-Nexfiber-{t.username}.rsc"
    # Semua perintah satu baris: CLI MikroTik tidak mendukung kelanjutan baris.
    lines = [
        f"# === VPN Nexfiber Setup - {t.username} ===",
        "",
        "# 1. Unduh sertifikat",
        f'/tool fetch url="{cert_base}/{CA_FILE}/{ca_tok}" dst-path={CA_FILE}',
        ":delay 2s",
        f'/tool fetch url="{cert_base}/{t.username}.crt/{token}" dst-path={t.username}.crt',
        ":delay 2s",
        f'/tool fetch url="{cert_base}/{t.username}.key/{token}" dst-path={t.username}.key',
        ":delay 3s",
        "",
        "# 2. Impor sertifikat",
        f'/certificate import file-name={CA_FILE} passphrase=""',
        ":delay 1s",
        f'/certificate import file-name={t.username}.crt passphrase=""',
        ":delay 1s",
        f'/certificate import file-name={t.username}.key passphrase=""',
        ":delay 1s",
        "",
        "# 3. Tambah klien OpenVPN",
        (f"/interface ovpn-client add name=ovpn-{t.username} connect-to={server} "
         f"port={port} mode=ip user={t.username} password={_rsc_quote(password)} "
         f"certificate={t.username}.crt_0 cipher=aes128 auth=sha1 "
         f"add-default-route=no use-peer-dns=no disabled=no"),
        "",
        "# 4. Bersihkan berkas dari MikroTik",
        f"/file remove {CA_FILE}",
        f"/file remove {t.username}.crt",
        f"/file remove {t.username}.key",
        f"/file remove {rsc_name}",
        ":delay 1s",
        "",
        "# 5. Selesai",
        f':log info "VPN Nexfiber setup selesai untuk {t.username}"',
        ":delay 2s",
        f"/interface ovpn-client print where name=ovpn-{t.username}",
        "",
        "# 6. Bersihkan skrip",
        ":delay 5s",
        "/system script remove vpn-setup",
    ]
    return rsc_name, "\n".join(lines) + "\n"


async def cert_path(db: AsyncSession, filename: str) -> Path:
    """Berkas sertifikat yang boleh diunduh token: CA + crt/key tunnel.

    crt/key hanya untuk tunnel yang barisnya masih hidup: berkas
    tunnel yang sudah dihapus tidak boleh tetap bisa diunduh
    pemegang token (putaran 25). CA dikecualikan."""
    if filename == CA_FILE:
        return CERT_DIR / CA_FILE
    m = re.match(r"^([A-Za-z0-9_-]{1,64})\.(crt|key)$", filename)
    if not m:
        raise NotFoundError("Berkas sertifikat tidak ditemukan")
    alive = await db.scalar(
        select(VpnTunnel.id).where(
            func.lower(VpnTunnel.username) == m.group(1).lower()))
    if not alive:
        raise NotFoundError("Berkas sertifikat tidak ditemukan")
    path = CERT_DIR / filename
    if not path.is_file():
        raise NotFoundError("Berkas sertifikat tidak ditemukan")
    return path
