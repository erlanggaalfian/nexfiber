"""Tes putaran 205 area A (API) dan B (lapisan data).

Yang dijaga:
- B205-1 _replacement_primary_vlan_id: master nonaktif (belum
  ter-push ke device) is not dipilih sebagai primary VLAN
  pengganti after aksi attached-vlans, definisi yang sama
  dengan _primary_vlan sinkron provisioning. Bentuk lama hanya
  menyaring tipe, sehingga primer bisa menunjuk master nonaktif
  yang is rejected jalur authorize dan dibalik diam-diam sinkron
  berikutnya. Status aktif disaring di query kandidat dan
  diValue ulang after kunci FOR SHARE.
- A205-1 tulis balik onu-mode: mode not PPPoE mengosongkan
  kredensial PPPoE lama, dan bridging/webpage/PPPoE
  mengosongkan IP WAN lama yang sudah not milik ONU ini.
  Bentuk lama membiarkan kredensial dan IP basi bertahan di DB
  sampai sinkron penuh berikutnya, sehingga Detail ONU dan
  modal yang dibuka ulang menampilkan keadaan lama. DHCP
  mempertahankan IP lama sampai sewa baru terbaca, preseden
  tulis balik mgmt-ip.
"""

from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.core.security import decrypt_secret
from app.services import onu_action_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


# --- B205-1: primer pengganti tidak menunjuk master nonaktif ------------------


class _VlanDb:
    """Sesi fake: execute menjawab kandidat dan baris terkunci.

    locked memetakan id kandidat ke (type, is_active) yang
    terbaca after kunci FOR SHARE; id tanpa entri menjawab
    baris hilang (None).
    """

    def __init__(self, candidates, locked):
        self._candidates = list(candidates)
        self._locked = dict(locked)
        self.statements = []
        self.lock_calls = 0

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        if "FOR SHARE" in _sql(stmt):
            self.lock_calls += 1
            params = stmt.compile().params
            candidate_id = next(iter(params.values()))
            row = self._locked.get(candidate_id)

            class _LockResult:
                def first(self):
                    return row

            return _LockResult()
        rows = self._candidates

        class _Result:
            def all(self):
                return list(rows)

        return _Result()

    async def scalar(self, stmt, *_a, **_kw):
        # Bentuk lama membaca tipe terkunci lewat scalar; fake
        # menjawab tipe saja supaya tes ini gagal lewat asersi
        # pada kode lama, bukan galat metode hilang.
        self.lock_calls += 1
        params = stmt.compile().params
        candidate_id = next(iter(params.values()))
        row = self._locked.get(candidate_id)
        return None if row is None else row[0]


def _onu(olt_id=3):
    return SimpleNamespace(olt_id=olt_id)


async def test_primer_pengganti_query_kandidat_menyaring_aktif():
    db = _VlanDb(candidates=[(42, 400, 3, "internet", True)],
                 locked={42: ("internet", True)})
    chosen = await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [400])
    assert chosen == 42
    sql = _sql(db.statements[0])
    # Putaran 232: query kandidat membaca tipe + status aktif
    # semua baris master nomor yang diminta; presedensi tipe
    # (baris OLT menang atas global) dan saringan aktif dinilai
    # service dari baris itu, bukan saringan SQL.
    assert "vlans.type" in sql
    assert "vlans.is_active" in sql
    # Kunci membaca tipe dan status aktif sekaligus.
    lock_sql = _sql(db.statements[1])
    assert "FOR SHARE" in lock_sql
    assert "vlans.type" in lock_sql and "vlans.is_active" in lock_sql


async def test_primer_pengganti_nonaktif_sesudah_kunci_dilewati():
    # Master OLT sendiri dinonaktifkan di antara bacaan kandidat
    # dan kunci: penilaian ulang melewatinya ke kandidat global
    # yang aktif, sama seperti tipe yang berubah management.
    db = _VlanDb(candidates=[(7, 100, 3, "internet", True), (5, 100, None, "internet", True)],
                 locked={7: ("internet", False), 5: ("internet", True)})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100]) == 5
    assert db.lock_calls == 2


async def test_primer_pengganti_semua_nonaktif_menjawab_none():
    # Semua kandidat tersisa nonaktif sesudah kunci: primer
    # dikosongkan (None), bukan menunjuk master yang belum
    # ter-push ke device.
    db = _VlanDb(candidates=[(7, 100, 3, "internet", True), (5, 200, None, "internet", True)],
                 locked={7: ("internet", False), 5: ("internet", False)})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100, 200]) is None


async def test_primer_pengganti_urutan_prioritas_tidak_berubah():
    # Penjaga: nomor pertama menang, OLT sendiri di atas global,
    # untuk kandidat aktif normal.
    db = _VlanDb(candidates=[(5, 100, None, "internet", True), (6, 200, 3, "internet", True), (7, 100, 3, "internet", True)],
                 locked={5: ("internet", True), 6: ("internet", True),
                         7: ("internet", True)})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100, 200]) == 7


# --- A205-1: tulis balik onu-mode mencerminkan device ----------------------


def _onu_wan(**overrides):
    onu = SimpleNamespace(
        onu_mode="routing", wan_mode="pppoe", wan_vlan=15,
        wan_remote_access=False, pppoe_username="pelanggan@isp",
        pppoe_password_enc="ciphertext-lama",
        wan_ip_address="172.29.97.35")
    for key, value in overrides.items():
        setattr(onu, key, value)
    return onu


def test_onu_mode_bridging_mengosongkan_kredensial_dan_ip_wan():
    onu = _onu_wan()
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "bridging", "wan_vlan": 15, "wan_remote": False})
    assert onu.wan_mode == "bridging"
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None
    assert onu.wan_ip_address is None


def test_onu_mode_webpage_mengosongkan_kredensial_dan_ip_wan():
    onu = _onu_wan()
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "routing", "wan_mode": "webpage", "wan_vlan": 15,
        "wan_remote": True})
    assert onu.wan_mode == "webpage"
    assert onu.wan_remote_access is True
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None
    assert onu.wan_ip_address is None


def test_onu_mode_static_mengganti_ip_dan_mengosongkan_kredensial():
    onu = _onu_wan()
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "routing", "wan_mode": "static", "wan_vlan": 15,
        "wan_ip": "172.29.97.50", "wan_remote": False})
    assert onu.wan_ip_address == "172.29.97.50"
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None


def test_onu_mode_dhcp_mempertahankan_ip_lama_tanpa_kredensial():
    # Sewa DHCP baru belum diketahui sampai sync/refresh-ip
    # berikutnya: IP lama dipertahankan seperti tulis balik
    # mgmt-ip, tetapi kredensial PPPoE tetap dikosongkan.
    onu = _onu_wan()
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 15,
        "wan_remote": False})
    assert onu.wan_ip_address == "172.29.97.35"
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None


def test_onu_mode_pppoe_menulis_kredensial_baru_dan_mengosongkan_ip():
    onu = _onu_wan(wan_mode="static", pppoe_username=None,
                   pppoe_password_enc=None)
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 15,
        "pppoe_username": "baru@isp", "pppoe_password": "rahasia-baru",
        "wan_remote": False})
    assert onu.pppoe_username == "baru@isp"
    assert decrypt_secret(onu.pppoe_password_enc) == "rahasia-baru"
    # IP statis lama sudah dilepas device; IP sesi PPP baru
    # dipelajari sync/refresh-ip berikutnya.
    assert onu.wan_ip_address is None
