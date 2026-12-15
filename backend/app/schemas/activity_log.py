"""Logs — PRD 3.4.15. Satu kategori = prefix `action` sebelum titik (onu/olt/user/vlan/...)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator

from app.core.serial import serial_out
from app.schemas.master_data import required_text_out
from app.schemas.user import username_out

LogCategory = Literal["authorize", "reboot", "service", "delete", "olt", "user", "login"]

# Prefix action -> kategori filter UI. Beberapa action onu masuk kategori lebih spesifik
# daripada entity_type-nya (mis. onu.delete -> "delete", bukan "onu").
_CATEGORY_BY_ACTION: dict[str, LogCategory] = {
    "onu.authorize": "authorize",
    "onu.reboot": "reboot",
    # Kategori tidak bergantung transport (putaran 505): reboot dan
    # factory reset lewat ACS TR-069 adalah operasi yang sama dengan
    # jalur CLI/job, jadi masuk Reboot/Delete yang sama, bukan
    # Service. Penghapusan record ACS juga penghapusan.
    "onu.tr069_reboot": "reboot",
    # Ejaan nama lain operasi yang sama (putaran 535): reboot
    # massal satu PON dan aksi langsung Detail ONU adalah reboot/
    # factory reset yang sama, bukan olt/service. Baris intent
    # (onu.action.*.intent) bukan operasi dan tetap service.
    "olt.pon_reboot_onus": "reboot",
    "onu.action.reboot": "reboot",
    "onu.action.restore-factory": "delete",
    "onu.delete": "delete",
    "onu.restore_factory": "delete",
    "onu.tr069_factory_reset": "delete",
    "onu.tr069_delete_device": "delete",
    "onu.apply_speed_profile": "service",
    "onu.set_vlan": "service",
    "onu.set_state": "service",
    "user.login": "login",
}


def category_of(action: str) -> LogCategory:
    if action in _CATEGORY_BY_ACTION:
        return _CATEGORY_BY_ACTION[action]
    # Konsisten dengan kolom generated category (CATEGORY_CASE_SQL di
    # models/activity_log): semua penghapusan (apa pun prefix-nya)
    # adalah kategori "delete", dan user.login adalah "login", bukan
    # "user". Sebelumnya keduanya jatuh ke kategori prefix sehingga
    # filter Hapus menyembunyikan sebagian besar penghapusan.
    # Akhiran _delete adalah penghapusan yang sama (putaran 520):
    # vpn.tunnel_delete dan tr069.profile_delete sebelumnya jatuh
    # ke service hanya karena ejaan namanya; delete_reason dan
    # delete_requested bukan penghapusan dan tidak ikut.
    if action.endswith((".delete", "_delete")) \
            or action == "onu.restore_factory":
        return "delete"  # type: ignore[return-value]
    if action == "user.login":
        return "login"  # type: ignore[return-value]
    entity = action.split(".", 1)[0]
    return "olt" if entity == "olt" else "user" if entity == "user" else "service"  # type: ignore[return-value]


# Dipakai service buat filter kategori -> daftar action persis, karena category_of() tidak
# invertible 1:1 (mis. semua "entity.xxx" generik jatuh ke "service"/"olt"/"user" by default).
_KNOWN_ACTIONS = [
    "onu.authorize", "onu.reboot", "onu.delete", "onu.restore_factory",
    "onu.apply_speed_profile", "onu.set_vlan", "onu.set_state", "onu.refresh_detail",
    "user.login", "user.create", "user.update", "user.delete", "user.reset_password",
    "olt.delete",
    "olt.create", "olt.update", "olt.delete", "olt.test_connection",
    "vlan.create", "vlan.update", "vlan.set_ports", "vlan.delete",
    "speed_profile.create", "speed_profile.update", "speed_profile.delete", "speed_profile.push",
    "zone.create", "zone.update", "zone.delete",
    "splitter.create", "splitter.update", "splitter.delete",
    "onu_type.create", "onu_type.update", "onu_type.delete",
    "onu_preset.create", "onu_preset.delete",
]


def actions_for_category(category: LogCategory) -> list[str]:
    # LEGACY, hanya untuk test: filter DB sekarang memakai kolom
    # generated category (dihitung dari action), supaya aksi baru
    # tidak pernah hilang dari filter hanya karena belum ditambahkan
    # ke daftar ini.
    return [a for a in _KNOWN_ACTIONS if category_of(a) == category]


class LogRow(BaseModel):
    id: int
    created_at: datetime
    username: str | None
    action: str
    # str toleran, bukan Literal (306 B3): nilai datang dari
    # kolom generated DB; migrasi masa depan yang menambah
    # kategori lalu rollback kode tidak boleh menjatuhkan
    # seluruh daftar Logs (dan Dashboard recent_activity)
    # menjadi 500. LogCategory tetap tipe parameter filter.
    category: str
    olt_id: int | None
    olt_name: str | None
    onu_id: int | None
    onu_serial: str | None
    entity_type: str
    entity_id: str | None
    success: bool
    # Daftar log membawa raw sebatas RAW_LIST_LIMIT karakter per field
    # (raw_truncated=True bila dipotong, teks utuh di GET /api/logs/{id});
    # aktivitas terbaru Dashboard tidak membawa raw sama sekali
    # (raw_* None) tetapi has_raw tetap memberi tahu ada transkripnya.
    raw_command: str | None
    raw_output: str | None
    has_raw: bool = False
    raw_truncated: bool = False

    # Identitas hasil join kanonis seperti permukaan entitasnya
    # (putaran 557): username strip+lowercase (UserOut 551),
    # nama OLT strip maks 100 (OltOut 541), serial uppercase
    # tanpa spasi tepi (normalize_serial). Nilai warisan di luar
    # domain tulis tampil apa adanya, baris log tidak hilang.
    _v_username_out = field_validator("username", mode="before")(
        username_out)
    _v_olt_name_out = field_validator("olt_name", mode="before")(
        required_text_out(100))
    _v_onu_serial_out = field_validator("onu_serial", mode="before")(
        serial_out)


class LogPage(BaseModel):
    items: list[LogRow]
    total: int
    page: int
    size: int
