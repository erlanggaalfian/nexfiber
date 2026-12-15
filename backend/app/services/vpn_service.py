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
memberi akses download berkas tunnel yang diminta.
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
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import false, func, select, text, true
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.ipv4 import (
    StaticIpv4Error,
    normalize_host_token,
    normalize_ipv4_network,
)
from app.core.exceptions import (
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    integrity_constraint,
    is_unique_violation,
)
from app.core.payload_int import payload_id
from app.core.rbac import load_actor, require_manager, require_superadmin
from app.core.serial import ascii_lower, ascii_lower_sql
from app.core.security import decrypt_credential, decrypt_secret, encrypt_secret
from app.models.setting import Setting
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.repositories import setting_repo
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


def _coerce_settings(stored: dict) -> dict:
    """Pengaturan VPN tersimpan -> nilai sah per kunci.

    Satu definisi koersi untuk daftar VPN dan konsumen lain, pola
    _coerce_advanced pengaturan lanjutan: enabled hanya bool
    sejati, port int ketat 1..65535, host/subnet hanya teks.
    Nilai korup suntingan manual (port "banana", host angka)
    sebelumnya diteruskan mentah ke VpnListOut dan menjatuhkan
    GET daftar dengan galat validasi respons 500. Bentuk teks
    subnet/host yang tidak sah secara semantik tetap diteruskan
    apa adanya: validate_settings menilai semantiknya di jalur
    simpan/skrip, dan cek overlap route memperlakukan subnet tak
    ter-parse sebagai tidak diketahui, bukan mengarang default.
    api_token_enc hanya diteruskan bila teks.
    """
    from app.core.payload_int import strict_int

    out = dict(DEFAULTS)
    enabled = stored.get("enabled")
    if isinstance(enabled, bool):
        out["enabled"] = enabled
    port = strict_int(stored.get("port"))
    if port is not None and 1 <= port <= 65535:
        out["port"] = port
    for key in ("server_host", "subnet"):
        value = stored.get(key)
        if isinstance(value, str):
            out[key] = value
    enc = stored.get("api_token_enc")
    if isinstance(enc, str):
        out["api_token_enc"] = enc
    return out


async def get_settings(db: AsyncSession) -> dict:
    row = await db.get(Setting, SETTING_KEY)
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
    return _coerce_settings(stored)


async def _raw_settings(db: AsyncSession) -> dict:
    """Pengaturan tersimpan apa adanya di atas DEFAULTS, tanpa
    koersi tipe: jalur yang memvalidasi di titik pakai (skrip
    MikroTik, simpan pengaturan) wajib melihat nilai korup
    sebagai galat 422, bukan nilai bawaan hasil koersi baca
    (port "banana" menjadi 1194 diam-diam di skrip, putaran
    265). Koersi baca hanya untuk jalur tampil/cek overlap."""
    row = await db.get(Setting, SETTING_KEY)
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
    return {**DEFAULTS, **stored}


def validate_settings(value: dict) -> dict:
    """Validasi pengaturan VPN sebelum disimpan.

    server_host mengalir apa adanya ke skrip .rsc MikroTik
    (connect-to= dan URL download sertifikat): spasi, tanda kutip,
    atau skema URL di dalamnya merusak skrip atau menyisipkan
    perintah. Subnet harus CIDR IPv4 sah dan disimpan ternormalisasi.
    Host kosong sah (belum diatur; endpoint skrip menolak jujur).
    """
    out = dict(value)
    # Port dan enabled dinilai di sini juga (putaran 115): port
    # "banana" dari pemanggil non-router sebelumnya tersimpan lalu
    # membuat respons pengaturan gagal validasi, dan enabled
    # string "false" terbaca aktif oleh konsumen truthy.
    if "port" in out:
        # None eksplisit sebelumnya tersimpan dan merusak respons
        # pengaturan (putaran 139).
        from app.core.payload_int import payload_int

        out["port"] = payload_int(out["port"], "port", 1, 65535)
    if "enabled" in out and not isinstance(out["enabled"], bool):
        raise ValidationAppError("enabled must be true or false")
    if out.get("server_host") is not None\
            and not isinstance(out.get("server_host"), str):
        # 123 sebelumnya terkoersi "123" dan lolos regex hostname.
        raise ValidationAppError("VPN public host must be text")
    host = str(out.get("server_host") or "").strip()
    if host:
        # Satu definisi core.ipv4.normalize_host_token (putaran
        # 184): bentuk IPv4 dinilai IPv4 unicast (putaran 178),
        # nama host dinilai per label. Definisi yang sama kini
        # dipakai server SIP, server NTP, dan host URL TR-069.
        try:
            host = normalize_host_token(host, "VPN public host",
                                        allow_loopback=False)
        except StaticIpv4Error as exc:
            raise ValidationAppError(str(exc)) from exc
    out["server_host"] = host
    if not isinstance(out.get("subnet"), str):
        # 123 sebelumnya menjadi IPv4Network("123") = 0.0.0.123/32
        # tersimpan diam-diam (putaran 139).
        raise ValidationAppError("VPN subnet must be IPv4 CIDR text")
    subnet = out["subnet"].strip()
    # Jaringan unicast utuh dan cukup lebar untuk server plus
    # satu klien (putaran 178): 0.0.0.0/0 menelan semua route
    # tunnel masa depan lewat cek overlap, multicast/reserved/
    # loopback tidak pernah menjadi jaringan tunnel, dan
    # /31-/32 tidak menyisakan alamat klien OpenVPN.
    # StaticIpv4Error dan normalize_ipv4_network diimpor di
    # tingkat modul (putaran 184): impor lokal di sini membuat
    # nama StaticIpv4Error menjadi variabel lokal fungsi dan
    # cabang host di atas meledak UnboundLocalError.

    try:
        out["subnet"] = normalize_ipv4_network(
            subnet, "Subnet VPN", max_prefixlen=30)
    except StaticIpv4Error as exc:
        raise ValidationAppError(
            f"{exc} (needs IPv4 CIDR): {subnet[:80]}") from exc
    return out


async def save_settings(db: AsyncSession, value: dict, user_id: int | None) -> None:
    await setting_repo.upsert_setting(
        db, SETTING_KEY, value, description="VPN OpenVPN",
        updated_by=user_id)


async def update_settings(db: AsyncSession, changes: dict,
                          user_id: int) -> dict:
    """Gabung perubahan pengaturan di bawah kunci advisory per kunci.

    Baca-ubah-tulis tanpa kunci saling menimpa: PUT server_host
    bersamaan download skrip pertama (yang membuat token induk)
    mengembalikan server_host ke nilai lama diam-diam (putaran
    109). Urutan validasi sama dengan jalur router lama: gabung,
    validasi bentuk, cek subnet terhadap route, simpan. Pemanggil
    yang commit."""
    # Gerbang peran service cermin router superadmin (putaran
    # 115): tanda tangan hanya membawa user_id, jadi peran aktor
    # dibaca dari baris pengguna sebelum kunci apa pun diambil.
    if not isinstance(changes, dict):
        raise ValidationAppError("VPN settings body must be an object")
    unknown = set(changes) - {"enabled", "server_host", "port", "subnet"}
    if unknown:
        # Kunci asing sebelumnya ikut tersimpan ke JSONB dan nilai
        # null dilewati diam-diam (putaran 139).
        from app.core.exceptions import short_names

        raise ValidationAppError(
            f"Unknown VPN settings field: {short_names(unknown)}")
    for _key, _value in changes.items():
        if _value is None:
            raise ValidationAppError(f"Field '{_key}' must not be null")
    # Aktor lima kolom (putaran 593): gerbang ini hanya membaca
    # deleted_at + role; entitas penuh ikut menarik password_hash.
    actor = await load_actor(db, payload_id(user_id, "user_id"))
    if actor is None or actor.deleted_at is not None:
        raise ForbiddenError("Only a Superadmin can do this")
    require_superadmin(actor)
    await setting_repo.lock_setting(db, SETTING_KEY)
    # Kunci route yang sama dengan jalur tunnel: ganti subnet dan
    # tulis route bersamaan tidak boleh saling melewati cek
    # overlap-nya (putaran 115).
    await _lock_vpn_routes(db)
    cfg = await _raw_settings(db)
    for key, value in changes.items():
        if value is not None:
            cfg[key] = value
    cfg = validate_settings(cfg)
    # Subnet baru tidak boleh menelan route tunnel yang sudah ada
    # (kebalikan cek overlap saat route ditulis).
    await check_subnet_against_routes(db, cfg["subnet"])
    await save_settings(db, cfg, user_id)
    return cfg


async def api_token(db: AsyncSession, cfg: dict | None = None) -> str:
    """Token download MikroTik; dibuat sekali lalu tersimpan terenkripsi.

    cfg boleh dipasok pemanggil yang baru saja membaca pengaturan
    (skrip MikroTik membaca pengaturan untuk host/port lalu butuh
    dua token turunan): tanpa pasokan ini baris pengaturan yang
    sama dibaca tiga kali per download skrip (putaran 57).
    """
    if cfg is None:
        cfg = await get_settings(db)
    enc = cfg.get("api_token_enc")
    if enc:
        try:
            return decrypt_secret(base64.b64decode(enc))
        except Exception:
            pass
    # Pembuatan token pertama di bawah kunci advisory + baca ulang:
    # dua unduhan skrip bersamaan sebelumnya membuat dua token
    # induk berbeda dan yang terakhir menang, sehingga skrip
    # pertama membawa turunan induk yang kalah dan unduhan
    # sertifikatnya ditolak 403 (putaran 109). Token hanya
    # digabung ke dict segar, bukan snapshot pemanggil.
    await setting_repo.lock_setting(db, SETTING_KEY)
    fresh = await get_settings(db)
    enc = fresh.get("api_token_enc")
    if enc:
        try:
            return decrypt_secret(base64.b64decode(enc))
        except Exception:
            pass
    token = secrets.token_urlsafe(32)
    fresh["api_token_enc"] = base64.b64encode(encrypt_secret(token)).decode()
    await save_settings(db, fresh, None)
    await db.commit()
    return token


def _derive_token(master: str, scope: str) -> str:
    return hmac.new(master.encode(), f"vpn-download:{scope}".encode(),
                    hashlib.sha256).hexdigest()[:48]


async def tunnel_token(db: AsyncSession, tunnel: VpnTunnel,
                       cfg: dict | None = None) -> str:
    """Token download terikat satu tunnel (putaran 28, diperketat 322).

    Token global lama membuka berkas semua tunnel: satu skrip .rsc
    yang bocor memberi .key dan skrip berisi password tunnel lain.
    Token kini turunan HMAC dari token induk tersimpan; token
    induk sendiri tidak pernah keluar. Scope berawalan "tunnel:"
    memisahkan domainnya dari token CA.

    Derivasi lama hanya bergantung username (putaran 322 A322-1):
    token adalah kredensial bearer permanen untuk skrip .rsc
    berisi kata sandi terdekripsi dan berkas .key, tetapi ganti
    kata sandi tunnel tidak mencabutnya — pemegang token lama
    mengunduh ulang skrip berisi kata sandi baru — dan tunnel
    yang dihapus lalu dibuat ulang berusername sama menghidupkan
    token lama. Scope kini memuat id baris tunnel dan sidik
    password_enc: ganti kata sandi menulis ciphertext Fernet
    baru (IV acak) sehingga sidiknya berubah dan token lama
    mati, dan baris tunnel baru ber-id baru. Sidik ciphertext
    bukan kata sandi dan tidak membocorkan plaintext; token
    induk tetap satu-satunya rahasia derivasi.
    """
    enc = bytes(tunnel.password_enc or b"")
    fingerprint = hashlib.sha256(enc).hexdigest()[:32]
    return _derive_token(
        await api_token(db, cfg), f"tunnel:{tunnel.id}:{fingerprint}")


async def ca_token(db: AsyncSession, cfg: dict | None = None) -> str:
    """Token download CA: berkas publik, tetapi endpoint tetap bertoken."""
    return _derive_token(await api_token(db, cfg), "ca")


def _token_matches(given: str, expected: str) -> bool:
    """Perbandingan token unduh yang tidak meledak atas non-ASCII.

    Token sah adalah hexdigest ASCII, tetapi token kiriman klien
    datang dari URL dan boleh memuat karakter non-ASCII:
    compare_digest atas dua str menolaknya dengan TypeError,
    sehingga predikat otorisasi menjawab 500 alih-alih tidak
    cocok. Bentuk bytes menerima teks apa pun dan tetap
    perbandingan waktu-konstan (putaran 610); surrogatepass
    menutup surogat tunggal pemanggil non-router yang
    UnicodeEncodeError pada encode polos."""
    return hmac.compare_digest(
        given.encode("utf-8", "surrogatepass"),
        expected.encode("utf-8", "surrogatepass"))


async def token_ok_tunnel(db: AsyncSession, tunnel_id: int,
                          given: str | None) -> bool:
    # Predikat otorisasi tidak boleh 500 atas masukan sampah:
    # token bukan-teks membuat compare_digest TypeError dan id
    # bukan-int membuat db.get galat tipe. Keduanya "tidak cocok"
    # jujur (False), bukan galat server (putaran 142).
    if not given or not isinstance(given, str):
        return False
    try:
        tunnel_id = payload_id(tunnel_id, "tunnel_id")
    except ValidationAppError:
        return False
    t = await db.get(VpnTunnel, tunnel_id)
    if t is None:
        return False
    return _token_matches(given, await tunnel_token(db, t))


async def token_ok_cert(db: AsyncSession, filename: str,
                        given: str | None) -> bool:
    """Token cocok dengan berkas yang diminta: CA memakai token CA,
    crt/key memakai token tunnel pemilik berkas itu."""
    if not given or not isinstance(given, str)\
            or not isinstance(filename, str):
        return False
    if filename == CA_FILE:
        return _token_matches(given, await ca_token(db))
    m = re.fullmatch(r"([A-Za-z0-9_-]{1,64})\.(crt|key)", filename)
    if not m:
        return False
    # Token dinilai dari baris tunnel pemilik berkas (putaran
    # 322): derivasi dari nama berkas saja membuat token tunnel
    # yang sudah dihapus tetap sah atas berkas .key yang
    # tertinggal di disk, dan token lama hidup lagi saat
    # username dipakai ulang. Tunnel tidak ada = tidak sah.
    t = await db.scalar(select(VpnTunnel).where(
        ascii_lower_sql(VpnTunnel.username) == ascii_lower(m.group(1))))
    if t is None:
        return False
    return _token_matches(given, await tunnel_token(db, t))


def _counter_value(token: str) -> int | None:
    """Counters byte status log -> int, atau None bila tidak sah.

    str.isdigit() menerima digit Unicode non-desimal (mis. '²')
    yang ditolak int() dengan ValueError, dan token ribuan digit
    melewati batas konversi int Python: keduanya meledakkan
    parse_status_log dan menggagalkan sinkron VPN seluruh tunnel
    hanya karena satu baris log rusak. Token sah adalah digit
    ASCII pendek (penghitung byte OpenVPN berorde uint64).
    Batas 20 digit saja belum cukup (putaran 619): token 20 digit
    seperti 99999999999999999999 jauh di atas maksimum uint64 dan
    mustahil sebagai counter nyata, jadi nilai di atas
    2**64 - 1 adalah tanpa bacaan, bukan bytes tampil."""
    if token.isascii() and token.isdigit() and len(token) <= 20:
        value = int(token)
        return value if value <= 2**64 - 1 else None
    return None


def _ip_value(token: str | None) -> str | None:
    """IP status log -> bentuk kanonis, atau None bila tidak sah.

    Sama seperti _counter_value: satu baris log rusak (Real Address
    kepanjangan, Virtual Address bukan IP) tidak boleh menggagalkan
    sinkron seluruh tunnel lewat StringDataRightTruncation pada
    commit, dan IP sampah tidak boleh diteruskan sebagai argumen
    route ke helper sudo (putaran 110). Alamat unspecified,
    multicast, dan reserved adalah sampah yang sama (putaran
    176 D2): Virtual Address 224.0.0.1/0.0.0.0 sebelumnya lolos
    menjadi next-hop `ip route replace` yang selalu gagal di
    helper dan tunnel tampil connected ber-IP mustahil. IPv6
    unicast tetap sah (Real Address klien IPv6); loopback
    dibiarkan karena klien lab bisa menyambung dari host yang
    sama dan nilai itu hanya tampilan client_ip.
    """
    if not token:
        return None
    text = token.strip().strip("[]")
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    if addr.is_unspecified or addr.is_multicast or addr.is_reserved:
        return None
    return str(addr)


def parse_status_log(text: str) -> dict[str, dict]:
    """status-version 2 -> {CN: {client_ip, tunnel_ip, bytes_in, bytes_out}}.

    CN duplikat (putaran 251 D2): dua baris CLIENT_LIST CN sama
    muncul saat sesi tumpang tindih (reconnect, duplicate-cn) dan
    bentuk lama last-wins diam-diam, sehingga tunnel_ip dan route
    dipasang ke sesi terakhir tanpa bukti sesi mana yang memegang
    CN. Klaim identik adalah satu nilai sah; klaim sah yang
    berbeda membuat field itu tidak ter-resolve (None), pola
    parser konflik repo lain. Kehadiran CN tetap bukti klien
    tersambung: tunnel tidak ditandai disconnected hanya karena
    fieldnya berkonflik, dan route tidak dipasang ke IP tebakan
    (_apply_routes berhenti pada tunnel_ip None). Baris
    ROUTING_TABLE duplikat ber-IP berbeda dinilai sama.
    """
    candidates: dict[str, dict[str, list]] = {}
    routing_candidates: dict[str, list] = {}

    def offer(bucket: dict, key: str, value) -> None:
        if value is None:
            return
        values = bucket.setdefault(key, [])
        if value not in values:
            values.append(value)

    for line in text.splitlines():
        parts = line.split(",")
        if parts[0] == "CLIENT_LIST" and len(parts) >= 6 and parts[1] != "Common Name":
            cn = parts[1]
            fields = candidates.setdefault(cn, {})
            offer(fields, "client_ip",
                  _ip_value(parts[2].rsplit(":", 1)[0]))
            offer(fields, "tunnel_ip", _ip_value(parts[3]))
            offer(fields, "bytes_in", _counter_value(parts[5]))
            offer(fields, "bytes_out",
                  _counter_value(parts[6]) if len(parts) > 6 else None)
        elif parts[0] == "ROUTING_TABLE" and len(parts) >= 3 and parts[1] != "Virtual Address":
            offer(routing_candidates, parts[2], _ip_value(parts[1]))

    def resolve(values: list):
        return values[0] if len(values) == 1 else None

    clients: dict[str, dict] = {}
    for cn, fields in candidates.items():
        info = {
            "client_ip": resolve(fields.get("client_ip", [])),
            "tunnel_ip": resolve(fields.get("tunnel_ip", [])),
            "bytes_in": resolve(fields.get("bytes_in", [])),
            "bytes_out": resolve(fields.get("bytes_out", [])),
        }
        if not info["tunnel_ip"]:
            info["tunnel_ip"] = resolve(routing_candidates.get(cn, []))
        clients[cn] = info
    return clients


# Cache bacaan status log per (path, mtime_ns, ukuran): daftar
# tunnel dipoll UI dan sinkron berkala membaca berkas yang sama,
# sedangkan OpenVPN hanya menulis ulang berkasnya saat keadaan
# klien berubah. Bentuk lama membaca + mem-parse seluruh berkas
# secara sinkron di event loop pada tiap GET /vpn/tunnels dan
# tiap siklus sinkron (putaran 105 E2). Kunci mtime+ukuran
# membuat isi berubah selalu terbaca ulang; berkas hilang/izin
# tetap OSError jujur dan tidak ikut ter-cache. Nilai cache
# hanya dibaca pemanggil (_out dan sync_status membaca field
# info, tidak menulisnya), jadi dict yang sama aman dibagi.
_status_log_cache: dict[tuple[str, int, int], dict[str, dict]] = {}
_status_log_lock = threading.Lock()


def _read_live_status_sync() -> dict[str, dict]:
    st = STATUS_LOG.stat()
    key = (str(STATUS_LOG), st.st_mtime_ns, st.st_size)
    with _status_log_lock:
        cached = _status_log_cache.get(key)
    if cached is not None:
        return cached
    text = STATUS_LOG.read_text(errors="replace")
    # Log status version 2 selalu diakhiri baris END: bacaan
    # tanpa terminator itu adalah berkas yang sedang ditulis
    # ulang OpenVPN (terpotong di tengah), bukan daftar klien
    # yang lebih pendek. Mem-parse-nya apa adanya membuat
    # sinkron menandai tunnel yang belum tertulis disconnected
    # dan mencabut route-nya (putaran 209 D3). Bacaan tidak
    # utuh diperlakukan tidak terbaca (OSError, pola berkas
    # hilang): keadaan terakhir dipertahankan pemanggil dan
    # hasil parsial tidak masuk cache. END wajib baris isi
    # TERAKHIR (putaran 278 D2): END di tengah diikuti baris
    # isi lain berarti bacaan tercampur dua generasi tulis,
    # bukan daftar klien yang sah.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[-1] != "END":
        raise OSError(
            "log status OpenVPN tidak berakhir terminator END; "
            "bacaan tidak utuh")
    live = parse_status_log(text)
    with _status_log_lock:
        _status_log_cache.clear()
        _status_log_cache[key] = live
    return live


async def _read_live_status() -> dict[str, dict]:
    """Status log live tanpa memblokir event loop: stat/baca/parse
    berjalan di thread pool, cache mtime menahan bacaan ulang."""
    return await asyncio.to_thread(_read_live_status_sync)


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
            f"VPN command exceeded the {int(timeout)} second limit: "
            f"{args[1] if len(args) > 1 else args[0]}") from None
    except BaseException:
        # Pembatalan luar (batas siklus/shutdown) membatalkan
        # communicate tanpa membunuh helper (putaran 297):
        # helper yatim bisa menerapkan route/CCD sesudah
        # transaksi DB pemanggil rollback. Bunuh dan tunggu
        # proses anak, lalu teruskan galat aslinya.
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.shield(proc.wait())
        except BaseException:
            pass
        raise
    if proc.returncode != 0:
        raise DriverError(
            f"VPN command failed ({args[1] if len(args) > 1 else args[0]}): "
            f"{err.decode(errors='replace').strip()[:200]}")


# Penulisan berkas helper terakhir yang sukses per kunci berkas
# (putaran 234 E): rekonsiliasi semenit menulis ulang CCD dan
# chap-secrets yang isinya identik lewat sudo tiap siklus
# (helper menulis tmp+mv tanpa membandingkan isi). Isi yang
# identik dengan penulisan sukses terakhir dilewati selama
# jendela rekonsiliasi; kegagalan helper tidak mencatat state
# sehingga siklus berikutnya tetap menulis (divergensi akibat
# kegagalan di tengah update/delete tetap sembuh siklus
# berikutnya), dan sesudah jendela berkas ditulis ulang supaya
# divergensi berkas lain (diubah tangan/terhapus) tetap sembuh
# sendiri. Jalur operator/kompensasi CCD selalu menulis
# (reconcile=False): kompensasi wajib menimpa berkas apa pun
# keadaan terakhirnya, bukan menilai dari ingatan proses.
_FILE_RECONCILE_WINDOW_S = 3600.0
_file_write_state: dict[str, tuple[str, float]] = {}
# Plafon entri state penulisan (putaran 337 E337-2): kunci per
# username tunnel yang terhapus lewat jalur selain _ccd_delete
# tidak pernah dibaca lagi. Eviksi hanya berarti berkas ditulis
# ulang siklus berikutnya. Plafon sama dengan batas koalesensi
# lain (5000).
_FILE_WRITE_STATE_MAX = 5000


async def _write_helper_file(key: str, args: list[str], content: str,
                             *, reconcile: bool) -> None:
    digest = hashlib.sha256(content.encode()).hexdigest()
    if reconcile:
        prev = _file_write_state.get(key)
        if prev is not None and prev[0] == digest\
                and time.monotonic() - prev[1] < _FILE_RECONCILE_WINDOW_S:
            return
    await _run(args, stdin=content)
    _file_write_state[key] = (digest, time.monotonic())
    if len(_file_write_state) > _FILE_WRITE_STATE_MAX:
        now = time.monotonic()
        for stale in [k for k, e in _file_write_state.items()
                      if k != key
                      and now - e[1] >= _FILE_RECONCILE_WINDOW_S]:
            del _file_write_state[stale]
        while len(_file_write_state) > _FILE_WRITE_STATE_MAX:
            oldest = min((k for k in _file_write_state if k != key),
                         key=lambda k: _file_write_state[k][1])
            del _file_write_state[oldest]


async def _ccd_write(username: str, routes: list[str],
                     *, reconcile: bool = False) -> None:
    await _write_helper_file(
        f"ccd:{username}", ["sudo", HELPER, "ccd-write", username],
        _ccd_content(routes), reconcile=reconcile)


async def _ccd_delete(username: str) -> None:
    await _run(["sudo", HELPER, "ccd-delete", username])
    # Berkas hilang: ingatan penulisan terakhir tidak lagi
    # menggambarkan berkas, jadi tunnel yang dibuat ulang
    # dengan routes sama tetap menulis CCD-nya.
    _file_write_state.pop(f"ccd:{username}", None)


def _ccd_content(routes: list[str]) -> str:
    # Route tersimpan korup dilewati lewat _route_networks yang
    # sama dengan cek overlap: bentuk lama melempar ValueError
    # atas entri rusak sehingga CCD tunnel itu tidak pernah
    # tertulis ulang (putaran 145).
    lines = [f"iroute {net.network_address} {net.netmask}"
             for net in _route_networks(routes)]
    return "\n".join(lines) + ("\n" if lines else "")


PROC_NET_ROUTE = Path("/proc/net/route")


def _read_kernel_routes() -> set[tuple[str, str, str]] | None:
    """Route IPv4 kernel sebagai {(dest, mask, gateway)} teks IP.

    Dibaca dari /proc/net/route (tanpa subprocess): rekonsiliasi
    semenit sebelumnya menjalankan `sudo helper route replace`
    per route per tunnel pada tiap siklus walau route kernelnya
    sudah persis sama (produksi 2026-12-10: 5 route = 5 spawn
    sudo semenit, spawn sudo terukur ~11 ms; biaya tumbuh linear
    mengikuti jumlah route semua tunnel). Route yang sudah ada
    dengan gateway yang sama tidak perlu di-replace ulang:
    keadaan kernel tetap diperiksa tiap siklus, jadi route yang
    hilang (tun dibuat ulang, route dihapus tangan) tetap
    dipasang lagi pada siklus yang sama seperti sebelumnya —
    yang dibuang hanya spawn sudo untuk route yang terbukti
    sudah terpasang. Kolom hex /proc little-endian. Berkas
    tidak terbaca/format asing = None (pemanggil jatuh ke
    replace tanpa syarat, perilaku lama), bukan bukti route
    kosong."""
    try:
        lines = PROC_NET_ROUTE.read_text(errors="replace").splitlines()
    except OSError:
        return None
    routes: set[tuple[str, str, str]] = set()
    for line in lines[1:]:
        fields = line.split()
        if len(fields) < 8:
            continue
        try:
            dest = str(ipaddress.IPv4Address(
                int(fields[1], 16).to_bytes(4, "little")))
            gateway = str(ipaddress.IPv4Address(
                int(fields[2], 16).to_bytes(4, "little")))
            mask = str(ipaddress.IPv4Address(
                int(fields[7], 16).to_bytes(4, "little")))
        except (ValueError, OverflowError):
            continue
        routes.add((dest, mask, gateway))
    return routes


async def _lock_tunnel(db: AsyncSession, tunnel_id: int) -> VpnTunnel | None:
    """Kunci baris tunnel FOR UPDATE dan segarkan dari DB.

    Efek eksternal tunnel (route kernel, CCD, chap) diturunkan
    dari potret baris sesi; tanpa kunci, update password-saja
    yang memuat tunnel sebelum update routes bersamaan commit
    memasang lagi route yang baru dicabut dan menimpa CCD
    dengan routes lama, meninggalkan route kernel yatim yang
    tidak pernah dicabut sync (putaran 292). Kunci baris
    menyerialkan update/delete/sync per tunnel sampai commit,
    dan populate_existing memastikan potret yang dibaca adalah
    keadaan ter-commit terakhir, bukan salinan identity map
    sebelum kunci. Sesi non-Postgres (fake tes) melewati
    kunci seperti _lock_vpn_routes: get polos bentuk lama,
    karena fake get tidak menerima kwarg kunci."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        return await db.get(VpnTunnel, tunnel_id,
                            with_for_update=True, populate_existing=True)
    return await db.get(VpnTunnel, tunnel_id)


def _expected_kernel_routes(tunnels) -> set[tuple[str, str, str]]:
    """Tripel (dest, mask, gateway) route kernel yang diharapkan
    DB: route tunnel terhubung lewat tunnel_ip-nya."""
    expected: set[tuple[str, str, str]] = set()
    for t in tunnels:
        if t.status != "connected" or not t.tunnel_ip:
            continue
        try:
            gateway = str(ipaddress.ip_address(str(t.tunnel_ip)))
        except ValueError:
            continue
        for net in _route_networks(t.routes):
            expected.add((str(net.network_address),
                          str(net.netmask), gateway))
    return expected


def _orphan_kernel_routes(present, expected, subnet) -> list[tuple[str, str]]:
    """Route kernel yatim: bergateway subnet VPN tetapi tidak
    diharapkan DB mana pun.

    Route yatim lahir dari balapan update/sync dan jendela
    crash di antara efek kernel dan commit; _apply_routes
    hanya memasang route DB dan tidak pernah mencabutnya,
    jadi tanpa sapuan ini route yang sudah dicabut operator
    tetap meneruskan traffic ke MikroTik yang salah selamanya
    (putaran 292). Route default tidak pernah disentuh:
    gateway subnet VPN pada route default bukan bentuk yang
    dipasang Nexfiber dan mencabutnya bisa memutus jalur
    server sendiri."""
    orphans: list[tuple[str, str]] = []
    for dest, mask, gateway in sorted(present):
        if dest == "0.0.0.0":
            continue
        try:
            gw = ipaddress.ip_address(gateway)
            net = ipaddress.IPv4Network(f"{dest}/{mask}")
        except ValueError:
            continue
        if not isinstance(gw, ipaddress.IPv4Address) or gw not in subnet:
            continue
        if (dest, mask, gateway) in expected:
            continue
        orphans.append((str(net), gateway))
    return orphans


async def _sweep_orphan_routes(db: AsyncSession, tunnels) -> None:
    """Cabut route kernel yatim bergateway subnet VPN (putaran 292).

    Jaring pengaman terakhir sesudah kunci baris: keadaan yang
    tidak terbukti (subnet tak terparse, tabel route tak
    terbaca, pengaturan gagal dibaca) melewatkan sapuan,
    bukan menebak route mana yang yatim."""
    try:
        cfg = await get_settings(db)
        subnet = ipaddress.IPv4Network(
            str(cfg.get("subnet") or ""), strict=False)
    except Exception:
        return
    present = await asyncio.to_thread(_read_kernel_routes)
    if present is None:
        return
    expected = _expected_kernel_routes(tunnels)
    for net, gateway in _orphan_kernel_routes(present, expected, subnet):
        try:
            await _run(["sudo", HELPER, "route", "del", net, gateway])
            logger.warning(
                "route kernel yatim VPN dicabut: %s via %s", net, gateway)
        except Exception:
            logger.warning(
                "gagal mencabut route kernel yatim VPN %s via %s",
                net, gateway, exc_info=True)


async def _apply_routes(tunnel: VpnTunnel, *, remove: bool = False) -> None:
    if not tunnel.tunnel_ip:
        return
    # Hanya jaringan sah yang diteruskan ke helper: entri korup
    # bukan teks sebelumnya menjadi argumen subprocess bukan
    # teks/teks karangan per karakter (putaran 145).
    nets = _route_networks(tunnel.routes)
    present: set[tuple[str, str, str]] | None = None
    gateway: str | None = None
    if not remove:
        # Baca tabel route kernel di thread pool (pola status
        # log): bacaan /proc kecil tetapi tidak boleh menahan
        # event loop, dan route yang sudah terpasang persis
        # (dest+mask+gateway tunnel ini) dilewati. Gateway dari
        # tunnel_ip terkanonisasi; tunnel_ip tak terparse
        # berarti tidak ada bukti route terpasang, jadi semua
        # route tetap di-replace seperti sebelumnya (helper
        # menilai argumennya sendiri).
        try:
            gateway = str(ipaddress.ip_address(str(tunnel.tunnel_ip)))
        except ValueError:
            gateway = None
        if gateway is not None:
            present = await asyncio.to_thread(_read_kernel_routes)
    for net in nets:
        if present is not None and gateway is not None and (
                str(net.network_address), str(net.netmask),
                gateway) in present:
            continue
        await _run(["sudo", HELPER, "route", "del" if remove else "replace",
                    str(net), tunnel.tunnel_ip])


def _chap_line(username: str, password: str) -> str | None:
    """Satu baris chap-secrets yang ter-parse pppd persis, atau None.

    pppd memisah field per whitespace dan mengenali string
    ber-quote dua dengan escape backslash (getword). Password
    warisan/impor yang memuat spasi sebelumnya terurai menjadi
    field lain: secret terpotong pada spasi pertama dan sisa
    katanya menjadi kolom IP, sehingga kredensial L2TP tunnel
    itu diam-diam salah tanpa satu pun galat tercatat.
    Password berkarakter kontrol tidak punya bentuk aman satu
    baris (newline menyisipkan baris chap asing), dan username
    di luar pola tulis tidak bisa menjadi field pertama yang
    sah: keduanya None, tunnelnya dilaporkan gagal seperti
    password_enc korup (putaran 151)."""
    if not isinstance(username, str) or not _USERNAME_RE.fullmatch(username):
        return None
    if not isinstance(password, str) or any(
            ord(c) < 32 or ord(c) == 127 for c in password):
        return None
    secret = password
    if not secret or any(c.isspace() for c in secret)\
            or '"' in secret or "\\" in secret or secret.startswith("#"):
        secret = '"' + secret.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{username}    l2tp-server    {secret}    *"


async def _sync_chap_secrets(db: AsyncSession, tunnels=None) -> list[str]:
    """Tulis chap-secrets dari DB; kembalikan username yang gagal.

    Isolasi per tunnel: satu password_enc korup dulu menggagalkan
    seluruh chap-sync tiap siklus sehingga pembaruan tunnel lain
    ikut tertahan tanpa batas. Tunnel korup dilewati (kredensial
    L2TP-nya memang tidak terbaca) dan dilaporkan, tunnel lain
    tetap tertulis (putaran 110).

    `tunnels`: baris yang sudah dimuat pemanggil dalam sesi yang
    sama (sinkron status semenit memuat seluruh tunnel lalu
    commit; expire_on_commit=False membuat atributnya tetap
    sah). Bentuk lama memilih ulang seluruh tunnel sebagai
    entitas penuh sesudah commit itu pada tiap siklus —
    statement dan hidrasi kedua untuk data yang sama persis
    (putaran 270 E). Pemanggil kompensasi create/update/delete
    tidak meneruskan barisnya: jalur itu wajib membaca keadaan
    DB segar sesudah tulisannya sendiri.
    """
    # Satu kunci advisory transaksi untuk semua penulis
    # chap (putaran 297): bentuk lama menulis berkas dari
    # potret pemanggil sesudah kunci barisnya lepas,
    # sedangkan create/update/delete menulis dari bacaan
    # segar tanpa kunci bersama, jadi penulis terakhir
    # menang dan tunnel baru bisa hilang dari chap atau
    # password lama kembali sampai siklus berikutnya.
    # Di bawah kunci ini baris dibaca ulang segar
    # (populate_existing melawan potret identity map
    # basi); kunci xact bertahan sampai commit pemanggil,
    # jadi penulis bersamaan menunggu lalu membaca
    # keadaan ter-commit penulis sebelumnya. Baris
    # pending pemanggil sendiri (create/update sebelum
    # commit) terlihat oleh bacaan segar sesi yang sama.
    await _lock_vpn_chap(db)
    rows = (await db.execute(
        select(VpnTunnel).order_by(VpnTunnel.id)
        .execution_options(populate_existing=True))).scalars().all()
    if tunnels is not None and not rows:
        # Sesi fake tanpa baris DB: potret pemanggil
        # adalah satu-satunya sumber barisnya.
        rows = tunnels
    lines = ["# Auto-generated by Nexfiber — do not edit manually",
             "# client    server    secret    IP addresses"]
    failed: list[str] = []
    for t in rows:
        try:
            password = decrypt_credential(
                t.password_enc, "VPN tunnel password")
        except Exception:
            logger.warning(
                "chap-sync melewati tunnel %s: password tidak "
                "terbaca", t.username, exc_info=True)
            failed.append(t.username)
            continue
        line = _chap_line(t.username, password)
        if line is None:
            logger.warning(
                "chap-sync melewati tunnel %s: kredensial tidak "
                "bisa ditulis aman ke chap-secrets", t.username)
            failed.append(t.username)
            continue
        lines.append(line)
    # reconcile=True aman untuk semua pemanggil chap (termasuk
    # kompensasi): helper chap-sync menulis tmp+mv atomik, jadi
    # penulisan sukses terakhir adalah isi berkas saat ini dan
    # isi identik memang tidak perlu ditulis ulang; isi
    # kompensasi yang berbeda dari state selalu menulis.
    await _write_helper_file("chap", ["sudo", HELPER, "chap-sync"],
                             "\n".join(lines) + "\n", reconcile=True)
    return failed


SEEN_STAMP_MAX_AGE_S = 300.0


def _seen_stamp_stale(last_seen_at, now: datetime) -> bool:
    """Cap terlihat kosong/tidak terbaca/menua melewati ambang.

    Cap naive (baris warisan) tidak bisa dibandingkan dengan now
    berzona: dinilai menua supaya cap segar berzona menimpanya,
    bukan meledakkan perbandingan."""
    if last_seen_at is None or getattr(last_seen_at, "tzinfo", None) is None:
        return True
    return (now - last_seen_at).total_seconds() > SEEN_STAMP_MAX_AGE_S


async def sync_status(db: AsyncSession, *, apply_routes: bool = True) -> dict:
    """Sinkronkan status dari status log OpenVPN per CN; terapkan routes.

    Status log tidak terbaca (berkas hilang / izin) BUKAN bukti nol
    klien: keadaan terakhir di DB dipertahankan apa adanya dan tidak
    ada route yang dicabut, hasil ditandai status_log_readable False.
    Log terbaca tetapi kosong dari klien tetap berarti semua putus."""
    tunnels = (await db.execute(select(VpnTunnel))).scalars().all()
    try:
        live = await _read_live_status()
    except OSError:
        # Hitungan eksplisit per status (putaran 316): bentuk
        # lama disconnected = total - connected mengklaim
        # setiap status di luar kosakata sebagai terputus.
        # Domain DB memang terikat constraint dua nilai, tetapi
        # hitungan tidak lagi bergantung pada asumsi itu:
        # status asing jatuh ke unknown, bukan disconnected.
        connected = sum(1 for t in tunnels if t.status == "connected")
        disconnected = sum(
            1 for t in tunnels if t.status == "disconnected")
        return {"total": len(tunnels), "connected": connected,
                "disconnected": disconnected,
                "unknown": len(tunnels) - connected - disconnected,
                "status_log_readable": False}
    now = datetime.now(UTC)
    # Status yang benar-benar ter-commit siklus ini (putaran
    # 316): hitungan hasil dinilai dari keadaan DB akhir,
    # bukan dari enumerasi awal. Tunnel yang commit-nya
    # gagal (rollback) atau terhapus di tengah siklus tidak
    # ikut terhitung; bentuk lama menghitung connected
    # sebelum commit dan memasukkan tunnel terhapus ke
    # total/disconnected, jadi angka hasil bisa mengaku
    # keadaan yang tidak pernah tersimpan.
    persisted: list[str] = []
    route_failures: list[str] = []
    locked_tunnels: list[VpnTunnel] = []
    # Urutan kunci menaik per id: sync manual bersamaan dengan
    # sync worker tidak saling menunggu melingkar. Baris nyata
    # selalu ber-id; getattr menjaga namespace fake lama yang
    # tidak membawa id tetap terurut stabil.
    # Commit per tunnel (putaran 297, sisa B296-6): bentuk
    # lama menahan kunci FOR UPDATE SEMUA tunnel dalam satu
    # transaksi sambil menjalankan helper eksternal per
    # tunnel, jadi update/delete tunnel menunggu seluruh
    # siklus dan satu galat DB di tengah meracuni sesi
    # sehingga tunnel berikutnya ikut gagal dan commit akhir
    # meledak. Kini kunci satu tunnel hanya hidup selama
    # helper tunnel itu; galat DB me-rollback tunnel itu
    # saja, galat helper tetap memersist statusnya seperti
    # sebelumnya (route gagal dilaporkan, siklus berikutnya
    # merekonsiliasi).
    for t in sorted(tunnels, key=lambda row: getattr(row, "id", 0) or 0):
        info = live.get(t.username)
        # Isolasi per tunnel: kegagalan helper satu tunnel tidak
        # boleh menghentikan sinkron tunnel lain pada siklus ini.
        try:
            # Kunci baris + segarkan sebelum efek eksternal
            # (putaran 292): potret daftar awal bisa basi oleh
            # update/delete bersamaan — sync tanpa kunci
            # memasang lagi route yang baru dicabut update dan
            # menulis CCD tunnel yang baru dihapus. Tunnel yang
            # hilang di bawah kunci dilewati, bukan dihidupkan.
            # Baris nyata selalu ber-id; namespace fake lama
            # tanpa id tidak punya baris untuk dikunci.
            _tid = getattr(t, "id", None)
            locked = await _lock_tunnel(db, _tid) if _tid is not None else t
            if locked is None:
                continue
            t = locked
            locked_tunnels.append(t)
            if info:
                # Cap terlihat hanya ditulis bila keadaan berubah
                # atau cap menua melewati ambang (putaran 234 E,
                # pola cap terlihat ONU): bentuk lama meng-UPDATE
                # baris tunnel tiap siklus semenit walau status
                # dan IP sama persis (produksi: 13.141 UPDATE
                # untuk 2 baris tunnel). Cap hanya dibaca tampilan
                # "terakhir terlihat"; ambang 5 menit menjaga
                # tampilan itu segar skala menit, dan transisi/IP
                # berubah selalu menulis cap segar.
                changed = t.status != "connected"\
                    or t.client_ip != info["client_ip"]\
                    or t.tunnel_ip != info["tunnel_ip"]
                t.status = "connected"
                t.client_ip = info["client_ip"]
                t.tunnel_ip = info["tunnel_ip"]
                if changed or _seen_stamp_stale(t.last_seen_at, now):
                    t.last_seen_at = now
                if apply_routes:
                    # Rekonsiliasi tiap siklus, bukan hanya saat
                    # status/IP berubah: divergensi route/CCD akibat
                    # kegagalan helper di tengah update/delete sembuh
                    # sendiri di siklus berikutnya. Route yang sudah
                    # terpasang persis di kernel dilewati _apply_routes
                    # (putaran 261 E) tanpa mengendurkan penyembuhan
                    # itu: tabel route tetap diperiksa tiap siklus.
                    await _apply_routes(t)
                    await _ccd_write(t.username, t.routes, reconcile=True)
            elif t.status == "connected":
                if apply_routes:
                    await _apply_routes(t, remove=True)
                t.status = "disconnected"
                t.client_ip = None
                t.tunnel_ip = None
            await db.commit()
            persisted.append(t.status)
        except SQLAlchemyError:
            # Galat DB meracuni transaksi tunnel ini saja:
            # rollback melepaskan kuncinya dan sesi bersih
            # untuk tunnel berikutnya, bukan kegagalan
            # berantai sampai commit akhir.
            await db.rollback()
            logger.warning("sinkron VPN gagal untuk tunnel %s",
                           t.username, exc_info=True)
            route_failures.append(t.username)
        except Exception:
            logger.warning("sinkron VPN gagal untuk tunnel %s",
                           t.username, exc_info=True)
            route_failures.append(t.username)
            # Kegagalan helper bukan kegagalan DB: status
            # tunnel ini tetap dipersist seperti bentuk lama
            # (route yang gagal dilaporkan dan direkonsiliasi
            # siklus berikutnya). Commit yang ikut gagal
            # me-rollback tunnel ini saja.
            try:
                await db.commit()
                persisted.append(t.status)
            except Exception:
                await db.rollback()
    if apply_routes and len(locked_tunnels) == len(tunnels):
        # Sapuan route yatim sesudah semua tunnel diproses:
        # himpunan diharapkan dinilai dari keadaan DB akhir
        # siklus ini, bukan potret awal. Commit per tunnel
        # melepas kunci di antara proses dan sapuan, jadi
        # sapuan mengunci ulang seluruh tunnel (urutan id)
        # dalam transaksinya sendiri: update bersamaan yang
        # memasang route baru menunggu sapuan selesai, bukan
        # route barunya tercabut sebagai yatim. Tunnel yang
        # hilang/gagal dikunci pada penguncian ulang membuat
        # himpunan diharapkan tidak terbukti utuh: sapuan
        # dilewati siklus ini daripada mencabut route tunnel
        # hidup yang kebetulan tidak terwakili.
        sweep_tunnels: list[VpnTunnel] = []
        sweep_complete = True
        for t in locked_tunnels:
            _tid = getattr(t, "id", None)
            relocked = await _lock_tunnel(db, _tid)\
                if _tid is not None else t
            if relocked is None:
                sweep_complete = False
                break
            sweep_tunnels.append(relocked)
        if sweep_complete:
            await _sweep_orphan_routes(db, sweep_tunnels)
            locked_tunnels = sweep_tunnels
        await db.commit()
    if apply_routes:
        # chap-secrets ikut direkonsiliasi dari DB tiap siklus:
        # kegagalan chap-sync di tengah update/delete tidak lagi
        # meninggalkan password basi tanpa batas waktu.
        try:
            # Baris terkunci saja (putaran 292): tunnel yang
            # terhapus di tengah siklus tidak lagi ada di DB,
            # dan menulis chap dari potret enumerasi awal
            # menghidupkan kredensialnya.
            chap_failed = await _sync_chap_secrets(db, locked_tunnels)
            route_failures.extend(chap_failed)
            # Lepas kunci chap xact segera: siklus ini tidak
            # punya tulisan DB tertunda sesudah chap, dan
            # penulis tunnel bersamaan tidak perlu menunggu
            # commit akhir pemanggil siklus.
            await db.commit()
        except Exception:
            logger.warning("chap-sync VPN gagal", exc_info=True)
            route_failures.append("chap-sync")
    connected = persisted.count("connected")
    disconnected = persisted.count("disconnected")
    return {"total": len(persisted), "connected": connected,
            "disconnected": disconnected,
            "unknown": len(persisted) - connected - disconnected,
            "status_log_readable": True,
            "route_failures": route_failures}


def _validate_username(username: str) -> str:
    if not isinstance(username, str):
        raise ValidationAppError("VPN username is required")
    username = username.strip()
    if not _USERNAME_RE.fullmatch(username):
        raise ValidationAppError(
            "VPN username may only contain letters, numbers, hyphens, and underscores (max 64)")
    return username


def _validate_routes(routes) -> list[str]:
    # Nilai bukan daftar (int/dict dari pemanggil non-router)
    # ditolak 422, bukan TypeError 500 saat diiterasi (putaran 115).
    if routes is not None and not isinstance(routes, (list, tuple)):
        raise ValidationAppError("Routes must be a list of IPv4 CIDRs")
    out: list[str] = []
    for rt in routes or []:
        if not isinstance(rt, str):
            # 123 sebelumnya menjadi route 0.0.0.123/32 yang masuk
            # CCD dan kernel (putaran 139).
            raise ValidationAppError("Route must be IPv4 CIDR text")
        rt = rt.strip()
        if not rt:
            # Entri kosong eksplisit tidak boleh diam-diam
            # mengosongkan daftar route (putaran 178): daftar
            # kosong berarti "tanpa route", entri kosong adalah
            # salah ketik.
            raise ValidationAppError("Route must not be empty")
        # strict: host-bits tidak dilebarkan diam-diam (dulu
        # 192.168.1.5/24 menjadi 192.168.1.0/24), dan jaringan
        # bukan unicast (loopback/multicast/reserved) tidak
        # masuk CCD/iroute. Gema nilai di dalam pesan dibatasi
        # normalize_ipv4_network lewat label tetap.
        try:
            net = normalize_ipv4_network(rt, "Route", strict=True)
        except ValueError:
            raise ValidationAppError(
                f"Invalid route (needs unicast IPv4 CIDR): "
                f"{rt[:80]}") from None
        out.append(str(net))
    if len(out) > 32:
        raise ValidationAppError("At most 32 routes per tunnel")
    return sorted(set(out))


def _route_networks(routes) -> list[ipaddress.IPv4Network]:
    """Route tersimpan -> network; entri rusak dilewati (data lama
    tidak boleh membuat pemeriksaan overlap meledak 500).

    Dinilai definisi unicast yang sama dengan jalur tulis
    _validate_routes (putaran 432): constraint DB hanya
    menegakkan array string, jadi baris warisan/suntingan
    manual berisi 0.0.0.0/0, loopback, atau multicast
    sebelumnya lolos ke iroute CCD, sudo route replace
    (route default lewat tunnel_ip), dan cek overlap yang
    ditelan route default tunnel lain. Duplikat (termasuk
    dua ejaan sesudah pelebaran host-bits warisan) runtuh
    ke satu dan daftar terplafon 32 seperti jalur tulis,
    supaya daftar korup raksasa tidak membengkakkan
    respons, berkas CCD, dan spawn sudo per entri."""
    # Bentuk bukan daftar (angka/objek JSONB korup) berarti tidak
    # ada route terbaca: iterasi angka meledak TypeError dan
    # menggagalkan cek overlap semua tunnel, teks terurai per
    # karakter (putaran 145).
    if not isinstance(routes, (list, tuple)):
        return []
    nets: list[ipaddress.IPv4Network] = []
    seen: set[ipaddress.IPv4Network] = set()
    for rt in routes:
        if len(nets) >= 32:
            break
        if not isinstance(rt, str):
            continue
        try:
            net = ipaddress.IPv4Network(
                normalize_ipv4_network(rt, "Route"))
        except ValueError:
            continue
        if net in seen:
            continue
        seen.add(net)
        nets.append(net)
    return nets


async def _lock_vpn_chap(db: AsyncSession) -> None:
    """Kunci advisory transaksi penulis chap-secrets
    (putaran 297, pola _lock_vpn_routes): menyerialkan
    baca-segar + tulis berkas chap semua pemanggil
    sampai commit pemanggil, sehingga penulis terakhir
    selalu membaca keadaan ter-commit penulis
    sebelumnya. Urutan kunci sesudah kunci route dan
    kunci baris tunnel pemanggil; pembaca chap tidak
    mengambil kunci baris, jadi tidak melingkar. Sesi
    non-Postgres (fake tes) melewatinya."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        await db.execute(text(
            "SELECT pg_advisory_xact_lock(hashtext('nexfiber_vpn_chap'))"))


async def _lock_vpn_routes(db: AsyncSession) -> None:
    """Kunci advisory transaksi untuk seluruh himpunan route VPN.

    Cek overlap membaca semua route lalu menulis; tanpa kunci, dua
    create/update bersamaan sama-sama lolos cek dan sama-sama
    commit route yang tumpang tindih, dan ganti subnet bersamaan
    bisa menelan route yang baru ditulis (putaran 115). Satu kunci
    untuk ketiga jalur (create tunnel, update tunnel, ganti
    subnet) menyerialkan cek+tulisnya sampai commit. Sesi
    non-Postgres (fake tes) melewatinya."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        await db.execute(text(
            "SELECT pg_advisory_xact_lock(hashtext('nexfiber_vpn_routes'))"))


async def _check_route_overlaps(db: AsyncSession, routes: list[str], *,
                                exclude_tunnel_id: int | None = None) -> None:
    """Route tunnel tidak boleh bertabrakan dengan tunnel lain/subnet VPN.

    iroute OpenVPN untuk network yang sama dari dua klien membuat
    kepemilikan route berpindah ke klien yang terakhir tersambung,
    dan route kernel `replace` per tunnel menimpa route tunnel
    lain: traffic ke network itu pergi ke MikroTik yang salah
    tanpa galat apa pun. Route yang menelan subnet tunnel sendiri
    (termasuk 0.0.0.0/0) sama destruktifnya. Keduanya ditolak di
    pintu masuk, bukan ditemukan dari traffic yang salah arah."""
    # Route usulan dinilai sebagai masukan, bukan data tersimpan:
    # _route_networks melewati bukan-unicast korup di sisi
    # tersimpan (putaran 432), tetapi usulan 0.0.0.0/0 pemanggil
    # non-router tetap ditolak eksplisit di sini, bukan diam-diam
    # dianggap tidak ada route.
    for rt in routes or []:
        if isinstance(rt, str):
            try:
                proposed = ipaddress.IPv4Network(rt.strip(), strict=False)
            except ValueError:
                continue
            if proposed.prefixlen == 0:
                raise ValidationAppError(
                    "Route 0.0.0.0/0 is not allowed: tunnel routes must be a "
                    "specific network behind the MikroTik")
    nets = _route_networks(routes)
    if not nets:
        return
    await _lock_vpn_routes(db)
    cfg = await get_settings(db)
    try:
        subnet = ipaddress.IPv4Network(str(cfg.get("subnet") or ""), strict=False)
    except ValueError:
        subnet = None
    for net in nets:
        if net.prefixlen == 0:
            raise ValidationAppError(
                "Route 0.0.0.0/0 is not allowed: tunnel routes must be a "
                "specific network behind the MikroTik")
        if subnet is not None and net.overlaps(subnet):
            raise ValidationAppError(
                f"Route {net} overlaps VPN subnet {subnet}")
    rows = (await db.execute(
        select(VpnTunnel.id, VpnTunnel.username, VpnTunnel.routes))).all()
    for tunnel_id, username, other_routes in rows:
        if exclude_tunnel_id is not None and tunnel_id == exclude_tunnel_id:
            continue
        for other in _route_networks(other_routes):
            for net in nets:
                if net.overlaps(other):
                    raise ConflictError(
                        f"Route {net} overlaps route of tunnel "
                        f"{username} ({other})")


async def check_subnet_against_routes(db: AsyncSession, subnet: str) -> None:
    """Subnet VPN baru tidak boleh menelan route tunnel yang ada.

    Kebalikan _check_route_overlaps untuk jalur pengaturan: subnet
    yang diganti menjadi network route tunnel membuat alamat
    tunnel klien bertabrakan dengan network di belakang MikroTik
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
                    f"Subnet VPN {net} overlaps route of tunnel "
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
        # Route tampil dari jaringan sah yang sama dengan jalur
        # kernel/CCD: bentuk korup bukan daftar meledak list()
        # atau terurai menjadi karakter (putaran 145).
        "id": t.id, "username": t.username,
        "routes": [str(net) for net in _route_networks(t.routes)],
        "status": status, "client_ip": client_ip,
        "tunnel_ip": tunnel_ip, "last_seen_at": t.last_seen_at,
        "cert_issued_at": t.cert_issued_at,
        "bytes_in": info.get("bytes_in") if info else None,
        "bytes_out": info.get("bytes_out") if info else None,
        "created_at": t.created_at, "updated_at": t.updated_at,
    }


async def list_tunnels(db: AsyncSession, user: User, *,
                       limit: int | None = None,
                       offset: int = 0) -> dict:
    """Daftar tunnel murni baca.

    Penulis status dan route satu-satunya adalah scheduler semenit
    dan endpoint sinkron eksplisit; GET ini hanya meng-overlay
    status log yang dibacanya sendiri, tanpa commit dan tanpa
    helper sudo. Gerbang peran service cermin router manager
    (putaran 160): daftar memuat username dan route tunnel.

    Plafon daftar master putaran 286 berlaku juga di sini
    (putaran 288): halaman tunnels berplafon MASTER_LIST_MAX
    lewat master_limit_offset, sedangkan total/connected/
    disconnected tetap hitungan global seluruh tunnel dari
    agregat SQL, bukan dari halaman yang kebetulan terambil.
    """
    require_manager(user)
    from app.core.pagination import master_limit_offset

    effective_limit, effective_offset = master_limit_offset(limit, offset)
    cfg = await get_settings(db)
    try:
        live = await _read_live_status()
        log_readable = True
    except OSError:
        live = {}
        log_readable = False
    # Total + connected + disconnected dalam SATU agregat
    # (putaran 308 B1, diperluas putaran 316): count terpisah
    # membaca snapshot READ COMMITTED berbeda, jadi tunnel
    # yang dibuat+terhubung (atau dihapus) di antaranya
    # membuat hitungan tidak menjumlah ke total yang sama.
    # Disconnected dinilai eksplisit, bukan total - connected:
    # status di luar kosakata connected/disconnected (domain
    # DB terikat constraint, tetapi hitungan tidak bergantung
    # padanya) jatuh ke unknown, selaras pill Unknown frontend
    # putaran 315, bukan diklaim terputus.
    if log_readable:
        connected_cond = (VpnTunnel.username.in_(list(live))
                          if live else false())
        disconnected_cond = (VpnTunnel.username.notin_(list(live))
                             if live else true())
    else:
        connected_cond = VpnTunnel.status == "connected"
        disconnected_cond = VpnTunnel.status == "disconnected"
    # Agregat + halaman dalam SATU statement (putaran 324 E,
    # sisa B319-1): agregat terpisah dari halaman membaca
    # snapshot READ COMMITTED lain, jadi tunnel yang dibuat
    # atau dihapus di antara keduanya membuat total tidak
    # menjumlah ke baris yang disajikan (halaman bisa memuat
    # tunnel di luar total, atau total menghitung tunnel
    # yang tidak pernah tampil di halaman mana pun). CTE
    # agregat selalu satu baris; LEFT JOIN dari CTE itu ke
    # CTE halaman membuat ekor paginasi kosong tetap
    # membawa hitungannya, pola daftar lain putaran 319/321.
    agg_cte = (select(func.count().label("total"),
                      func.count().filter(connected_cond)
                      .label("connected"),
                      func.count().filter(disconnected_cond)
                      .label("disconnected"))
               .select_from(VpnTunnel).cte("agg"))
    page_cte = (select(VpnTunnel.id)
                .order_by(VpnTunnel.username, VpnTunnel.id)
                .limit(effective_limit).offset(effective_offset)
                .cte("page"))
    # Hanya kolom yang dibaca _out: entitas penuh ikut menarik
    # password_enc tiap tunnel pada tiap muat daftar, padahal
    # daftar tidak pernah menampilkannya (putaran 57).
    rows = list(await db.execute(
        select(VpnTunnel, agg_cte.c.total, agg_cte.c.connected,
               agg_cte.c.disconnected)
        .select_from(agg_cte)
        .outerjoin(page_cte, true())
        .outerjoin(VpnTunnel, VpnTunnel.id == page_cte.c.id)
        .options(load_only(
            VpnTunnel.username, VpnTunnel.routes, VpnTunnel.status,
            VpnTunnel.client_ip, VpnTunnel.tunnel_ip,
            VpnTunnel.last_seen_at, VpnTunnel.cert_issued_at,
            VpnTunnel.created_at, VpnTunnel.updated_at))
        .order_by(VpnTunnel.username, VpnTunnel.id)))
    if not rows:
        total = connected = disconnected = 0
        tunnels = []
    else:
        total = int(rows[0][1] or 0)
        connected = int(rows[0][2] or 0)
        disconnected = int(rows[0][3] or 0)
        tunnels = [row[0] for row in rows if row[0] is not None]
    outs = [_out(t, live, log_readable=log_readable) for t in tunnels]
    return {
        "subnet": cfg["subnet"], "server_host": cfg["server_host"],
        "port": cfg["port"], "enabled": cfg["enabled"],
        "total": total, "connected": connected,
        "disconnected": disconnected,
        "unknown": total - connected - disconnected,
        "status_log_readable": log_readable,
        "tunnels": outs,
    }


async def _ensure_cert(username: str) -> bool:
    if (CERT_DIR / f"{username}.crt").exists():
        return False
    await _run(["sudo", CERT_SCRIPT, username], timeout=120.0)
    return True


def _validate_vpn_password(password) -> str:
    """Satu definisi aturan password tunnel (putaran 115): 6-128
    karakter tanpa spasi/karakter kontrol, cermin skema router.
    Batas atas sebelumnya hanya ada di skema."""
    if not isinstance(password, str) or len(password) < 6\
            or len(password) > 128:
        raise ValidationAppError("VPN password must be 6-128 characters")
    if any(c.isspace() for c in password):
        raise ValidationAppError("VPN password must not contain spaces")
    if any(ord(c) < 32 or ord(c) == 127 for c in password):
        # Definisi yang sama dengan _rsc_quote: password berkarakter
        # kontrol tidak bisa diterbitkan ke skrip MikroTik, jadi
        # ditolak sebelum sertifikat/CCD/chap-secrets disentuh.
        raise ValidationAppError("VPN password must not contain control characters")
    return password


def _require_tunnel_body(body, allowed: set) -> None:
    if not isinstance(body, dict):
        raise ValidationAppError("VPN tunnel body must be an object")
    unknown = set(body) - allowed
    if unknown:
        from app.core.exceptions import short_names

        raise ValidationAppError(
            f"Unknown VPN tunnel field: {short_names(unknown)}")


async def create_tunnel(db: AsyncSession, body: dict, user: User) -> dict:
    require_superadmin(user)
    _require_tunnel_body(body, {"username", "password", "routes"})
    username = _validate_username(body.get("username") or "")
    password = _validate_vpn_password(body.get("password"))
    routes = _validate_routes(body.get("routes"))
    exists = await db.scalar(
        select(VpnTunnel.id).where(ascii_lower_sql(VpnTunnel.username) == ascii_lower(username)))
    if exists:
        raise ConflictError(f"Username VPN {username} is already in use")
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
        # unik fungsional lipatan ASCII username menolak yang kedua di
        # flush. Itu konflik yang sama dengan cek exists, bukan
        # galat server 500.
        await db.rollback()
        constraint = integrity_constraint(exc) or ""
        if is_unique_violation(exc) and (
                "uq_vpn_tunnels_username" in constraint
                or "uq_vpn_tunnels_username" in str(getattr(exc, "orig", exc))):
            raise ConflictError(
                f"Username VPN {username} is already in use") from exc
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
        await _ccd_write(username, routes)
        await _sync_chap_secrets(db)
    except Exception:
        # Efek eksternal (cert/CCD/chap) tidak ikut rollback DB:
        # bersihkan supaya tidak ada akses VPN yatim tanpa baris
        # tunnel (putaran 25). Pembersihan best-effort, galat aslinya
        # yang diteruskan.
        await db.rollback()
        try:
            await _ccd_delete(username)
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
    try:
        await db.commit()
    except Exception:
        # Commit akhir gagal sesudah efek eksternal lahir: DB
        # kembali tanpa baris tunnel sedangkan cert/CCD/chap
        # sudah baru. Kompensasi hanya bila barisnya memang
        # tidak ada sesudah rollback (commit yang ternyata
        # mendarat di server tidak boleh dibersihkan) (putaran
        # 154).
        await db.rollback()
        exists = await db.scalar(select(func.count(VpnTunnel.id)).where(
            ascii_lower_sql(VpnTunnel.username) == ascii_lower(username)))
        if not exists:
            try:
                await _ccd_delete(username)
            except Exception:
                pass
            if issued or not cert_existed:
                for ext in ("crt", "key"):
                    try:
                        (CERT_DIR / f"{username}.{ext}").unlink(
                            missing_ok=True)
                    except OSError:
                        pass
            try:
                await _sync_chap_secrets(db)
            except Exception:
                pass
        raise
    return _out(t)


async def update_tunnel(db: AsyncSession, tunnel_id: int, body: dict,
                        user: User) -> dict:
    require_superadmin(user)
    # Kunci asing (mis. username) sebelumnya diabaikan diam-diam
    # dan PATCH menjawab sukses tanpa perubahan (putaran 139).
    _require_tunnel_body(body, {"password", "routes"})
    if "routes" in body and body["routes"] is None:
        raise ValidationAppError("routes must not be null")
    tunnel_id = payload_id(tunnel_id, "tunnel_id")
    # Kunci baris sebelum old_routes dibaca (putaran 292):
    # potret tanpa kunci bisa basi terhadap update routes
    # bersamaan yang commit di antaranya.
    t = await _lock_tunnel(db, tunnel_id)
    if t is None:
        raise NotFoundError(f"Tunnel VPN {tunnel_id} not found")
    old_routes = [str(net) for net in _route_networks(t.routes)]
    if "routes" in body:
        # Validasi + overlap sebelum mutasi apa pun (termasuk
        # password): penolakan tidak meninggalkan perubahan pending
        # di sesi yang bisa ikut ter-commit jalur lain.
        new_validated = _validate_routes(body.get("routes"))
        await _check_route_overlaps(db, new_validated,
                                    exclude_tunnel_id=t.id)
    password_changed = False
    if "password" in body and body["password"] is not None:
        # "" sebelumnya diabaikan diam-diam padahal skema patch
        # menuntut minimal 6 karakter (putaran 139).
        password = _validate_vpn_password(body["password"])
        t.password_enc = encrypt_secret(password)
        password_changed = True
    if "routes" in body:
        t.routes = new_validated
    new_routes = [str(net) for net in _route_networks(t.routes)]
    if new_routes == old_routes and not password_changed:
        # PATCH tanpa perubahan efektif (putaran 115): jangan tulis
        # log "vpn.tunnel_update" palsu dan jangan sentuh efek
        # eksternal (route kernel/CCD/chap) untuk perubahan yang
        # tidak terjadi.
        out = _out(t)
        await db.rollback()
        return out
    await db.flush()
    try:
        if t.status == "connected" and t.tunnel_ip:
            for rt in old_routes:
                if rt not in new_routes:
                    await _run(["sudo", HELPER, "route", "del", rt, t.tunnel_ip])
            await _apply_routes(t)
        await _ccd_write(t.username, new_routes)
        await _sync_chap_secrets(db)
    except Exception:
        # Efek eksternal tidak ikut rollback DB: kembalikan route,
        # CCD, dan chap ke keadaan DB lama supaya kernel tidak
        # menyimpang dari baris tunnel. Rekonsiliasi sync_status
        # semenit adalah jaring pengaman terakhirnya.
        await db.rollback()
        t = await _lock_tunnel(db, tunnel_id)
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
                await _ccd_write(t.username, t.routes)
                await _sync_chap_secrets(db)
            except Exception:
                pass
        raise
    await log_activity(db, action="vpn.tunnel_update", entity_type="vpn_tunnel",
                       entity_id=str(t.id), success=True, user_id=user.id)
    try:
        await db.commit()
    except Exception:
        # Kompensasi yang sama dengan kegagalan efek eksternal:
        # ia membaca baris segar dari DB dan menerapkan keadaan
        # DB itu ke kernel/CCD/chap, jadi benar baik commit
        # ternyata mendarat maupun tidak (putaran 154).
        await db.rollback()
        t = await _lock_tunnel(db, tunnel_id)
        if t is not None:
            try:
                if t.status == "connected" and t.tunnel_ip:
                    for rt in new_routes:
                        if rt not in old_routes:
                            await _run(["sudo", HELPER, "route", "del",
                                        rt, t.tunnel_ip])
                    await _apply_routes(t)
                await _ccd_write(t.username, t.routes)
                await _sync_chap_secrets(db)
            except Exception:
                pass
        raise
    return _out(t)


async def delete_tunnel(db: AsyncSession, tunnel_id: int, user: User) -> None:
    require_superadmin(user)
    tunnel_id = payload_id(tunnel_id, "tunnel_id")
    t = await _lock_tunnel(db, tunnel_id)
    if t is None:
        raise NotFoundError(f"Tunnel VPN {tunnel_id} not found")
    username = t.username
    try:
        if t.status == "connected" and t.tunnel_ip:
            await _apply_routes(t, remove=True)
        await _ccd_delete(username)
        await db.delete(t)
        await db.flush()
        await _sync_chap_secrets(db)
    except Exception:
        # Baris tunnel hidup lagi sesudah rollback: pasang kembali
        # route dan CCD-nya supaya DB dan kernel tidak menyimpang.
        await db.rollback()
        t = await _lock_tunnel(db, tunnel_id)
        if t is not None:
            try:
                if t.status == "connected" and t.tunnel_ip:
                    await _apply_routes(t)
                await _ccd_write(username, t.routes)
                await _sync_chap_secrets(db)
            except Exception:
                pass
        raise
    await log_activity(db, action="vpn.tunnel_delete", entity_type="vpn_tunnel",
                       entity_id=str(tunnel_id), success=True, user_id=user.id)
    try:
        await db.commit()
    except Exception:
        # Commit gagal: bila baris tunnel ternyata masih ada,
        # pasang kembali route/CCD/chap seperti kompensasi
        # kegagalan efek eksternal; bila baris sudah hilang
        # (commit mendarat), lanjutkan ke penghapusan
        # sertifikat di bawah (putaran 154).
        await db.rollback()
        t = await _lock_tunnel(db, tunnel_id)
        if t is not None:
            try:
                if t.status == "connected" and t.tunnel_ip:
                    await _apply_routes(t)
                await _ccd_write(username, t.routes)
                await _sync_chap_secrets(db)
            except Exception:
                pass
            raise
    # Sertifikat ikut dihapus sesudah commit: username yang dibuat
    # ulang harus menerima pasangan kunci baru, bukan kunci privat
    # lama yang mungkin sudah tersalin ke MikroTik pelanggan.
    # Pencabutan CRL tetap butuh verb helper tersendiri. Kegagalan
    # unlink dicatat: diam-diam menelannya membuat username yang
    # dibuat ulang memakai kunci lama tanpa jejak (putaran 154).
    for ext in ("crt", "key"):
        try:
            (CERT_DIR / f"{username}.{ext}").unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "gagal menghapus sertifikat VPN %s.%s sesudah "
                "tunnel dihapus; hapus manual supaya username "
                "yang dibuat ulang menerima kunci baru",
                username, ext)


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
            "VPN tunnel password contains control characters; "
            "change the tunnel password before downloading the script")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')\
        .replace("$", "\\$")
    return f'"{escaped}"'


async def mikrotik_script(db: AsyncSession, tunnel_id: int) -> tuple[str, str]:
    tunnel_id = payload_id(tunnel_id, "tunnel_id")
    t = await _lock_tunnel(db, tunnel_id)
    if t is None:
        raise NotFoundError(f"Tunnel VPN {tunnel_id} not found")
    # Username divalidasi ulang di titik pakai (putaran 401):
    # pembuatan tunnel menegakkan _USERNAME_RE, tetapi kolomnya
    # tanpa check constraint bentuk, jadi baris warisan/edit
    # manual bisa memuat spasi, kutip, garis miring, atau
    # newline. Nilai mentah itu sebelumnya mengalir ke path
    # sertifikat dan argumen sudo _ensure_cert, ke baris .rsc
    # tanpa kutip (sisipan perintah MikroTik), ke URL unduh
    # sertifikat, dan ke nama berkas Content-Disposition.
    # Bentuk ter-strip yang berbeda dari tersimpan juga ditolak:
    # CN sertifikat dan akun OpenVPN adalah nilai tersimpan,
    # skrip atas nama hasil strip menunjuk akun lain.
    username = _validate_username(t.username)
    if username != t.username:
        raise ValidationAppError(
            "VPN username may only contain letters, numbers, "
            "hyphens, and underscores (max 64)")
    await _ensure_cert(username)
    # Validasi ulang di titik pakai: baris pengaturan lama/manual
    # bisa memuat host/port yang tidak pernah melewati
    # validate_settings, dan keduanya mengalir ke skrip .rsc.
    # Bacaan mentah (bukan koersi baca) supaya port korup
    # menjawab 422, bukan skrip berport bawaan diam-diam
    # (putaran 265). Pengaturan dibaca sekali: token tunnel dan
    # token CA di bawah diturunkan dari bacaan yang sama.
    raw_cfg = await _raw_settings(db)
    cfg = validate_settings(raw_cfg)
    server = str(cfg["server_host"]).strip()
    if not server:
        raise ValidationAppError(
            "VPN public host is not set yet; set it in the VPN settings first")
    token = await tunnel_token(db, t, raw_cfg)
    ca_tok = await ca_token(db, raw_cfg)
    try:
        port = int(cfg["port"])
    except (TypeError, ValueError):
        raise ValidationAppError(
            "VPN port in settings is invalid; check the VPN settings") from None
    if not 1 <= port <= 65535:
        raise ValidationAppError(
            "VPN port in settings is invalid; check the VPN settings")
    password = decrypt_credential(t.password_enc, "VPN tunnel password")
    cert_base = f"https://{server}/api/vpn-cert"
    rsc_name = f"setup-VPN-Nexfiber-{username}.rsc"
    # Semua perintah satu baris: CLI MikroTik tidak mendukung kelanjutan baris.
    lines = [
        f"# === VPN Nexfiber Setup - {username} ===",
        "",
        "# 1. Download certificates",
        f'/tool fetch url="{cert_base}/{CA_FILE}/{ca_tok}" dst-path={CA_FILE}',
        ":delay 2s",
        f'/tool fetch url="{cert_base}/{username}.crt/{token}" dst-path={username}.crt',
        ":delay 2s",
        f'/tool fetch url="{cert_base}/{username}.key/{token}" dst-path={username}.key',
        ":delay 3s",
        "",
        "# 2. Import certificates",
        f'/certificate import file-name={CA_FILE} passphrase=""',
        ":delay 1s",
        f'/certificate import file-name={username}.crt passphrase=""',
        ":delay 1s",
        f'/certificate import file-name={username}.key passphrase=""',
        ":delay 1s",
        "",
        "# 3. Add OpenVPN client",
        (f"/interface ovpn-client add name=ovpn-{username} connect-to={server} "
         f"port={port} mode=ip user={username} password={_rsc_quote(password)} "
         f"certificate={username}.crt_0 cipher=aes128 auth=sha1 "
         f"add-default-route=no use-peer-dns=no disabled=no"),
        "",
        "# 4. Clean up files from the MikroTik",
        f"/file remove {CA_FILE}",
        f"/file remove {username}.crt",
        f"/file remove {username}.key",
        f"/file remove {rsc_name}",
        ":delay 1s",
        "",
        "# 5. Done",
        f':log info "VPN Nexfiber setup completed for {username}"',
        ":delay 2s",
        f"/interface ovpn-client print where name=ovpn-{username}",
        "",
        "# 6. Clean up the script",
        ":delay 5s",
        "/system script remove vpn-setup",
    ]
    return rsc_name, "\n".join(lines) + "\n"


async def cert_path(db: AsyncSession, filename: str) -> Path:
    """Berkas sertifikat yang boleh diunduh token: CA + crt/key tunnel.

    crt/key hanya untuk tunnel yang barisnya masih hidup: berkas
    tunnel yang sudah dihapus tidak boleh tetap bisa diunduh
    pemegang token (putaran 25). CA dikecualikan.

    Nama berkas crt/key dibangun dari username kanonis baris DB,
    bukan nama permintaan: token dan cek hidup tidak peka huruf,
    tetapi filesystem peka huruf, jadi permintaan huruf kecil untuk
    tunnel berusername huruf campuran sebelumnya menjawab 404
    walau berkasnya ada. Berkas CA yang hilang di server juga 404
    jujur, bukan 500 dari FileResponse atas path tak berwujud
    (putaran 97)."""
    if filename == CA_FILE:
        path = CERT_DIR / CA_FILE
        if not path.is_file():
            raise NotFoundError("Certificate file not found")
        return path
    if not isinstance(filename, str):
        raise NotFoundError("Certificate file not found")
    m = re.fullmatch(r"([A-Za-z0-9_-]{1,64})\.(crt|key)", filename)
    if not m:
        raise NotFoundError("Certificate file not found")
    username = await db.scalar(
        select(VpnTunnel.username).where(
            ascii_lower_sql(VpnTunnel.username) == ascii_lower(m.group(1))))
    if not username:
        raise NotFoundError("Certificate file not found")
    path = CERT_DIR / f"{username}.{m.group(2)}"
    if not path.is_file():
        raise NotFoundError("Certificate file not found")
    return path
