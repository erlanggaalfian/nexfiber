"""Pengaturan per OLT dan pengaturan lanjutan sistem (prototipe 2026-12-02).

Kredensial tidak pernah dikembalikan: respons hanya membawa penanda
keberadaan (has_*) dan nilai tersamar untuk username CLI. Field
rahasia pada permintaan bersifat tulis-saja dan disimpan terenkripsi.
"""

from ipaddress import IPv4Address

from pydantic import BaseModel, Field, field_validator

from app.schemas.base import PatchModel, StrictBool, StrictBoolOpt, StrictFloat, StrictInt, bounded_text_or_none
from app.schemas.master_data import (
    clean_name, clean_optional_community, clean_optional_text,
    required_text_out)


class OltSettingsOut(BaseModel):
    olt_id: int
    name: str
    host: str
    vendor: str
    model: str
    cli_protocol: str
    cli_port: int
    cli_username_masked: str
    has_cli_password: bool
    has_cli_enable_password: bool
    snmp_version: str
    snmp_port: int
    has_snmp_community: bool
    has_snmp_community_rw: bool
    max_onu_per_port: int
    software_version: bounded_text_or_none(100) = None
    hardware_version: bounded_text_or_none(50) = None
    connection_note: str | None
    signal_warn_dbm: float
    signal_critical_dbm: float
    reject_below_dbm: float | None
    ntp_servers: list[str]
    iptv_enabled: bool
    max_igmp_channels: int | None
    snmp_traps_enabled: bool

    # Nama/model kanonis yang sama dengan OltOut (putaran 541).
    _v_name_out = field_validator("name", mode="before")(
        required_text_out(100))
    _v_model_out = field_validator("model", mode="before")(
        required_text_out(50))


def _ntp_servers(values):
    """Daftar server NTP: maks 8 token host/IP yang dihubungi OLT.

    Tiap token dinilai definisi bersama
    core.ipv4.normalize_host_token (putaran 184): bentuk IPv4
    wajib unicast sah dan nama host dinilai per label. Bentuk
    lama hanya menolak spasi/kontrol dan token raksasa, jadi
    999.999.999.999 dan a;b tersimpan permanen di settings
    JSONB. Loopback ditolak: dari OLT, 127.0.0.1 menunjuk OLT
    itu sendiri."""
    if values is None:
        return values
    # Plafon 8 ditegakkan di definisi bersama ini, bukan hanya
    # max_length Field skema (putaran 628): gerbang service
    # update_olt_settings memakai fungsi yang sama untuk
    # pemanggil non-router, dan tanpa cek ini daftar sepanjang
    # apa pun tersimpan ke JSONB lalu tampilannya dipotong
    # diam-diam ke 8 oleh _ntp_servers_out. Dinilai atas daftar
    # mentah seperti max_length, sebelum dedup.
    if len(values) > 8:
        raise ValueError("At most 8 NTP servers")
    from app.core.ipv4 import StaticIpv4Error, normalize_host_token

    cleaned = []
    for value in values:
        token = clean_name(value)
        # max_length=8 pada field membatasi JUMLAH item, bukan
        # panjang tiap token: token host raksasa sebelumnya
        # tersimpan permanen di settings JSONB (putaran 115).
        if len(token) > 255:
            raise ValueError("NTP server must be at most 255 characters")
        try:
            token = normalize_host_token(token, "Server NTP",
                                         allow_loopback=False)
        except StaticIpv4Error as exc:
            raise ValueError(str(exc)) from exc
        if token not in cleaned:
            cleaned.append(token)
    return cleaned


def _host_ip(value):
    """Host OLT harus alamat IPv4 sah, sama seperti OltCreate/OltOut
    (IPv4Address): host IPv6 yang tersimpan membuat setiap respons OLT
    gagal validasi 500, dan string bebas menggagalkan job koneksi."""
    if value is None:
        return value
    try:
        return str(IPv4Address(value.strip()))
    except ValueError as exc:
        raise ValueError("Host must be a valid IPv4 address") from exc


class OltSettingsUpdate(PatchModel):
    # Null eksplisit ditolak PatchModel: service mengabaikan null di
    # semua field ini (pengosongan reject_below memakai flag
    # clear_reject_below), jadi null yang diterima diam-diam adalah
    # sukses palsu tanpa perubahan.
    name: str | None = Field(None, min_length=1, max_length=100)
    host: str | None = Field(None, max_length=45)
    cli_protocol: str | None = Field(None, pattern="^(ssh|telnet)$")
    cli_port: StrictInt | None = Field(None, ge=1, le=65535)
    cli_username: str | None = Field(None, min_length=1, max_length=100)
    cli_password: str | None = Field(None, min_length=1, max_length=1024)
    cli_enable_password: str | None = Field(None, max_length=1024)
    # Transport memperlakukan selain "2c" sebagai v1: versi bebas ("3",
    # "2C") akan diam-diam menurunkan protokol, jadi hanya dua nilai sah.
    snmp_version: str | None = Field(None, pattern="^(1|2c)$")
    snmp_port: StrictInt | None = Field(None, ge=1, le=65535)
    snmp_community: str | None = Field(None, min_length=1, max_length=255)
    snmp_community_rw: str | None = Field(None, max_length=255)
    max_onu_per_port: StrictInt | None = Field(None, ge=1, le=256)
    connection_note: str | None = Field(None, max_length=255)
    # Ambang dBm hidup di domain Rx sah (-40 <= dBm < 0, core.signal):
    # ambang >= 0 membuat SEMUA ONU ber-Rx sah masuk perhatian rx_warn
    # (rx < ambang selalu benar) dan reject_below >= 0 memperingatkan
    # setiap authorize; ambang < -40 tidak pernah tercapai. Batas lama
    # le=10 menerima keduanya diam-diam.
    signal_warn_dbm: StrictFloat | None = Field(None, ge=-40, lt=0)
    signal_critical_dbm: StrictFloat | None = Field(None, ge=-40, lt=0)
    reject_below_dbm: StrictFloat | None = Field(None, ge=-40, lt=0)
    clear_reject_below: StrictBool = False
    # Pengosongan field nullable mengikuti pola clear_reject_below:
    # tanpa flag ini max_igmp_channels dan kredensial opsional tidak
    # pernah bisa dikembalikan ke kosong dari UI.
    clear_max_igmp_channels: StrictBool = False
    clear_cli_enable_password: StrictBool = False
    clear_snmp_community_rw: StrictBool = False
    ntp_servers: list[str] | None = Field(None, max_length=8)
    iptv_enabled: StrictBoolOpt = None
    max_igmp_channels: StrictInt | None = Field(None, ge=1, le=1024)
    snmp_traps_enabled: StrictBoolOpt = None

    _v_name = field_validator("name", "cli_username")(clean_name)
    # Community distrip seperti jalur create/update OLT: spasi tepi
    # tersimpan membuat SNMP gagal autentikasi diam-diam; kosong
    # sesudah strip menjadi "" dan diabaikan service (pertahankan
    # tersimpan, pengosongan lewat flag clear_*).
    _v_community = field_validator("snmp_community", "snmp_community_rw")(
        clean_optional_community)
    _v_host = field_validator("host")(_host_ip)
    _v_ntp = field_validator("ntp_servers")(_ntp_servers)
    # Catatan koneksi kanonis seperti teks opsional lain
    # (putaran 499): spasi tepi dibuang, kosong menjadi None,
    # karakter kontrol ditolak; bentuk lama hanya membatasi
    # panjang sehingga spasi-saja dan newline tersimpan.
    _v_connection_note = field_validator("connection_note")(
        clean_optional_text)


class AdvancedSettingsOut(BaseModel):
    polling_status_seconds: int
    polling_metadata_seconds: int = 60
    polling_optical_seconds: int
    polling_unconfigured_seconds: int
    traffic_sample_minutes: int
    auto_save_config_enabled: bool
    auto_save_config_minutes: int
    auto_delete_missing_enabled: bool
    requires_worker_restart: bool = False


class AdvancedSettingsUpdate(PatchModel):
    # Null eksplisit ditolak PatchModel: dulu null dijawab 200 tanpa
    # perubahan tetapi requires_worker_restart menyala palsu karena
    # None dibandingkan dengan nilai berjalan sebelum dibuang.
    polling_status_seconds: StrictInt | None = Field(None, ge=30, le=3600)
    # Interval sinkron metadata ONU via SNMP (DECISIONS 2026-12-03):
    # scheduler membacanya sejak job itu ada, tetapi field ini belum ada
    # di schema sehingga nilainya tidak pernah bisa diatur operator
    # (extra=forbid menolaknya) dan selalu jatuh ke default 60.
    polling_metadata_seconds: StrictInt | None = Field(None, ge=30, le=3600)
    polling_optical_seconds: StrictInt | None = Field(None, ge=60, le=86400)
    polling_unconfigured_seconds: StrictInt | None = Field(None, ge=30, le=3600)
    traffic_sample_minutes: StrictInt | None = Field(None, ge=1, le=60)
    auto_save_config_enabled: StrictBoolOpt = None
    auto_save_config_minutes: StrictInt | None = Field(None, ge=5, le=1440)
    auto_delete_missing_enabled: StrictBoolOpt = None
