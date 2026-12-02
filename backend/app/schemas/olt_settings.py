"""Pengaturan per OLT dan pengaturan lanjutan sistem (prototipe 2026-12-02).

Kredensial tidak pernah dikembalikan: respons hanya membawa penanda
keberadaan (has_*) dan nilai tersamar untuk nama pengguna CLI. Field
rahasia pada permintaan bersifat tulis-saja dan disimpan terenkripsi.
"""

from pydantic import BaseModel, Field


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
    software_version: str | None
    hardware_version: str | None
    connection_note: str | None
    signal_warn_dbm: float
    signal_critical_dbm: float
    reject_below_dbm: float | None
    ntp_servers: list[str]
    iptv_enabled: bool
    max_igmp_channels: int | None
    snmp_traps_enabled: bool


class OltSettingsUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    host: str | None = Field(None, max_length=45)
    cli_protocol: str | None = Field(None, pattern="^(ssh|telnet)$")
    cli_port: int | None = Field(None, ge=1, le=65535)
    cli_username: str | None = Field(None, min_length=1, max_length=100)
    cli_password: str | None = Field(None, min_length=1)
    cli_enable_password: str | None = None
    snmp_version: str | None = Field(None, max_length=10)
    snmp_port: int | None = Field(None, ge=1, le=65535)
    snmp_community: str | None = Field(None, min_length=1)
    snmp_community_rw: str | None = None
    max_onu_per_port: int | None = Field(None, ge=1, le=256)
    connection_note: str | None = Field(None, max_length=255)
    signal_warn_dbm: float | None = Field(None, ge=-40, le=10)
    signal_critical_dbm: float | None = Field(None, ge=-40, le=10)
    reject_below_dbm: float | None = Field(None, ge=-40, le=10)
    clear_reject_below: bool = False
    ntp_servers: list[str] | None = None
    iptv_enabled: bool | None = None
    max_igmp_channels: int | None = Field(None, ge=1, le=1024)
    snmp_traps_enabled: bool | None = None


class AdvancedSettingsOut(BaseModel):
    polling_status_seconds: int
    polling_optical_seconds: int
    polling_unconfigured_seconds: int
    traffic_sample_minutes: int
    auto_save_config_enabled: bool
    auto_save_config_minutes: int
    auto_delete_missing_enabled: bool
    requires_worker_restart: bool = False


class AdvancedSettingsUpdate(BaseModel):
    polling_status_seconds: int | None = Field(None, ge=30, le=3600)
    polling_optical_seconds: int | None = Field(None, ge=60, le=86400)
    polling_unconfigured_seconds: int | None = Field(None, ge=30, le=3600)
    traffic_sample_minutes: int | None = Field(None, ge=1, le=60)
    auto_save_config_enabled: bool | None = None
    auto_save_config_minutes: int | None = Field(None, ge=5, le=1440)
    auto_delete_missing_enabled: bool | None = None
