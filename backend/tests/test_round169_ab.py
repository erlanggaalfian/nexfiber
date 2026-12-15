"""Putaran 169 (2026-12-08): audit A API + B lapisan data.

Tiga cacat kebenaran yang dikunci di sini:

1. Push TR-069 sukses palsu: mgmt_vlan profil yang belum installed
   Management IPnya di ONU (atau mode internet tanpa VLAN utama)
   dulu lolos enqueue dan worker, job sukses, config_method
   berubah tr069, padahal veip host 2 is not ber-IP dan ONU tidak
   akan pernah inform ke ACS. Gerbang jalur inform sekarang
   menolak 422 di enqueue dan permanen di worker.
2. /healthz menjawab ok walau PostgreSQL mati, sehingga gerbang
   deploy update.sh dan pemantau luar buta. Sekarang SELECT 1
   berbatas 2 seconds; gagal menjawab 503 db=false.
3. Batas serial item bulk 32 menolak ONU berserial 33-50 characters
   (kolom String(50), jalur satuan menerima) dengan 422. Batas
   disamakan 50.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.main import healthz
from app.schemas.onu import BulkActionBody
from app.services import tr069_service


class _RowsDb:
    """db.execute mengembalikan baris management VLAN installed."""

    def __init__(self, rows=(), vlan_row=None):
        self._rows = list(rows)
        self._vlan_row = vlan_row

    async def execute(self, _stmt):
        # Putaran 232: bacaan master VLAN lewat scalars entitas;
        # baris (nomor,) lama adalah master global management.
        rows = [SimpleNamespace(vlan_id=r[0], olt_id=None,
                                type="management") for r in self._rows]

        class _R:
            def scalars(self_inner):
                return iter(rows)

            def all(self_inner):
                return list(rows)

        return _R()

    async def get(self, _model, _pk):
        return self._vlan_row

    async def scalar(self, _stmt):
        # Probe keberadaan master VLAN (putaran 594).
        return self._vlan_row.id if self._vlan_row is not None else None


def _onu(**kw):
    base = dict(id=7, olt_id=3, service_vlan_ids=[15, 100], vlan_id=9)
    base.update(kw)
    return SimpleNamespace(**base)


def _profile(**kw):
    base = dict(id=5, vlan_mode="management", mgmt_vlan=None)
    base.update(kw)
    return SimpleNamespace(**base)


# --- 1. Gerbang jalur inform push TR-069 ---------------------------------

@pytest.mark.asyncio
async def test_mgmt_vlan_profil_belum_terpasang_ditolak():
    """Profil mgmt_vlan=999 ke ONU ber-Management IP VLAN 100:
    is rejected menyebut VLAN profil dan jalan perbaikannya."""
    with pytest.raises(ValidationAppError) as exc:
        await tr069_service._validate_tr069_push_path(
            _RowsDb([(100,)]), _onu(), _profile(mgmt_vlan=999),
            "management")
    assert "999" in str(exc.value)
    assert "Management IP" in str(exc.value)


@pytest.mark.asyncio
async def test_mgmt_vlan_profil_sama_terpasang_lolos():
    await tr069_service._validate_tr069_push_path(
        _RowsDb([(100,)]), _onu(), _profile(mgmt_vlan=100),
        "management")


@pytest.mark.asyncio
async def test_mgmt_vlan_kosong_jatuh_ke_terpasang_lolos():
    await tr069_service._validate_tr069_push_path(
        _RowsDb([(100,)]), _onu(), _profile(mgmt_vlan=None),
        "management")


@pytest.mark.asyncio
async def test_management_tanpa_ip_manajemen_ditolak():
    with pytest.raises(ValidationAppError):
        await tr069_service._validate_tr069_push_path(
            _RowsDb([]), _onu(service_vlan_ids=None),
            _profile(mgmt_vlan=None), "management")


@pytest.mark.asyncio
async def test_internet_tanpa_vlan_utama_ditolak():
    with pytest.raises(ValidationAppError):
        await tr069_service._validate_tr069_push_path(
            _RowsDb(), _onu(vlan_id=None),
            _profile(vlan_mode="internet"), "internet")


@pytest.mark.asyncio
async def test_internet_master_vlan_hilang_ditolak():
    with pytest.raises(ValidationAppError):
        await tr069_service._validate_tr069_push_path(
            _RowsDb(vlan_row=None), _onu(),
            _profile(vlan_mode="internet"), "internet")


@pytest.mark.asyncio
async def test_internet_vlan_utama_ada_lolos():
    await tr069_service._validate_tr069_push_path(
        _RowsDb(vlan_row=SimpleNamespace(id=9, vlan_id=15)), _onu(),
        _profile(vlan_mode="internet"), "internet")


@pytest.mark.asyncio
async def test_worker_menolak_push_saat_ip_manajemen_dilepas(monkeypatch):
    """Worker meValue ulang jalur inform: profil mgmt_vlan=100
    yang Management IPnya sudah dilepas after antre gagal
    permanen sebelum CLI dikirim."""
    onu = SimpleNamespace(
        id=7, olt_id=3, onu_index=1, vlan_id=None,
        serial_number="ZTEG12345678", service_vlan_ids=None)
    pon = SimpleNamespace(slot=1, port=1)
    profile = SimpleNamespace(
        id=5, is_active=True, password_enc=None,
        vlan_mode="management", mgmt_vlan=100, acs_url="http://acs",
        username="u", name="P", mgmt_priority=2)
    job = SimpleNamespace(id=3, created_by=None,
                          payload={"profile_id": 5})

    class _Db:
        async def get(self, _model, _id):
            return profile

        async def scalar(self, _stmt):
            return profile

        async def execute(self, _stmt):
            return iter([])

    driver = SimpleNamespace(set_tr069_profile=None)
    monkeypatch.setattr(
        tr069_service, "_load_onu_pon",
        _async_return((onu, pon)))
    with pytest.raises(ValidationAppError):
        await tr069_service.run_tr069_push(_Db(), job, driver)


def _async_return(value):
    async def _fn(*_args, **_kwargs):
        return value

    return _fn


# --- 2. healthz membuktikan DB hidup --------------------------------------

class _OkDb:
    async def execute(self, _stmt):
        return SimpleNamespace()


class _DownDb:
    async def execute(self, _stmt):
        raise ConnectionError("db mati")

    async def rollback(self):
        return None


@pytest.mark.asyncio
async def test_healthz_db_hidup_ok():
    assert await healthz(_OkDb()) == {"status": "ok", "db": True}


@pytest.mark.asyncio
async def test_healthz_db_mati_503():
    response = await healthz(_DownDb())
    assert response.status_code == 503
    assert b'"db":false' in response.body.replace(b" ", b"")


# --- 3. Serial bulk sejajar kolom String(50) -------------------------------

def test_bulk_serial_40_karakter_lolos():
    body = BulkActionBody(serials=["A" * 40], action="reboot_onu")
    assert body.serials == ["A" * 40]


def test_bulk_serial_51_karakter_422():
    with pytest.raises(ValidationError):
        BulkActionBody(serials=["A" * 51], action="reboot_onu")
