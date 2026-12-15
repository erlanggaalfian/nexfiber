"""Putaran 584 E/F: GET settings OLT tanpa entitas penuh.

Endpoint settings dipoll frontend tiap 15 detik di tab jaringan
Detail OLT (60 detik di tab Detail). _settings_out hanya
membaca belasan kolom tampilan plus settings, dan kelima
kredensialnya (cli_username + empat kolom *_enc) hanya dinilai
keberadaannya untuk penanda has_*/masker. Bentuk lama memakai
get_olt: entitas Olt utuh ikut menarik bytes kredensial
terenkripsi dan JSONB cards/capabilities/uplink_ports/
uplink_snapshot yang tidak pernah dibaca jalur ini.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import ForbiddenError, NotFoundError
from app.services import olt_service

_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)
_USER = SimpleNamespace(id=3, role="user", admin_id=2)

# Baris bentuk baru: kolom tampilan + boolean keberadaan
# kredensial, urutan sama dengan select repo.
_ROW = (5, "WNG", "10.0.0.5", "zte", "C320", "ssh", 22,
        True, True, False, "2c", 161, True, False, 128,
        "2.1.0", "1.0", {})

# Entitas bentuk lama (get_olt -> db.scalar) supaya kegagalan
# sebelum perbaikan adalah bentuk statement-nya, bukan crash fake.
_ENTITY = SimpleNamespace(
    id=5, name="WNG", host="10.0.0.5", vendor="zte", model="C320",
    cli_protocol="ssh", cli_port=22, cli_username="admin",
    cli_password_enc=b"enc", cli_enable_password_enc=None,
    snmp_version="2c", snmp_port=161, snmp_community_enc=b"enc",
    snmp_community_rw_enc=None, max_onu_per_port=128,
    software_version="2.1.0", firmware_version="1.0", settings={})


class _Result:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class _FakeDb:
    def __init__(self, found=True):
        self.found = found
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result(_ROW if self.found else None)

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return _ENTITY if self.found else None


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_get_olt_settings_tanpa_entitas_penuh_dan_bytes_kredensial():
    db = _FakeDb()
    out = await olt_service.get_olt_settings(db, 5, _ADMIN)
    assert out.olt_id == 5
    assert out.cli_username_masked == "********"
    assert out.has_cli_password is True
    assert out.has_cli_enable_password is False
    assert out.has_snmp_community is True
    assert out.has_snmp_community_rw is False
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    # JSONB besar yang tidak dibaca settings tidak ikut dimuat.
    assert "cards" not in sql
    assert "capabilities" not in sql
    assert "uplink_snapshot" not in sql
    assert "uplink_ports" not in sql
    # Kredensial hanya dinilai keberadaannya di SQL, bytes/nilai
    # aslinya tidak pernah dipilih.
    assert "length(olts.cli_password_enc)" in sql
    assert "length(olts.snmp_community_enc)" in sql
    assert "olts.cli_password_enc AS" not in sql
    assert "olts.cli_username AS" not in sql
    # Scope dan soft-delete tetap dinilai di statement yang sama.
    assert "owner_id" in sql
    assert "deleted_at IS NULL" in sql


async def test_get_olt_settings_tidak_ada_404():
    db = _FakeDb(found=False)
    with pytest.raises(NotFoundError):
        await olt_service.get_olt_settings(db, 5, _ADMIN)
    assert len(db.statements) == 1


async def test_get_olt_settings_role_user_ditolak_sesudah_scope():
    db = _FakeDb()
    with pytest.raises(ForbiddenError):
        await olt_service.get_olt_settings(db, 5, _USER)


async def test_get_olt_settings_id_bool_ditolak_tanpa_query():
    db = _FakeDb()
    with pytest.raises(Exception):
        await olt_service.get_olt_settings(db, True, _ADMIN)
    assert db.statements == []
