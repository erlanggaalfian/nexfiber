"""Putaran 482 area D: indeks service-port SNMP di luar domain.

Indeks service-port perangkat berbasis 1 dengan batas builder
1..512. Baris walk VLAN berindeks 0 atau 513 adalah baris agen
rusak: VLAN-nya tidak boleh menjadi klaim provisioning, dan
posisi itu wajib tidak terbaca supaya cermin mempertahankan
keadaan lama alih-alih mengadopsi VLAN karangan.
"""

from app.drivers.zte_c320 import OID_ONU_SERVICE_PORT_VLAN, ZteC320Driver

PON_IFINDEX = 268566784  # gpon-olt_1/2/1


class FakeSnmp:
    def __init__(self, rows):
        self.rows = rows

    async def bulkwalk(self, base_oid):
        return self.rows.get(base_oid, [])


def _driver(rows):
    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)
    driver._snmp = FakeSnmp(rows)  # noqa: SLF001 - test seam
    return driver


async def test_service_port_index_outside_domain_is_unresolved():
    base = OID_ONU_SERVICE_PORT_VLAN
    rows = {
        base: [
            # ONU 3: baris rusak mengapit satu baris sah. Indeks 0
            # berjalan lebih dulu dalam urutan walk, jadi tanpa
            # saringan domain VLAN 100 menjadi VLAN pertama.
            (f"{base}.{PON_IFINDEX}.3.0.100", 100),
            (f"{base}.{PON_IFINDEX}.3.1.15", 15),
            (f"{base}.{PON_IFINDEX}.3.513.200", 200),
            # ONU 4: hanya baris rusak, tidak ada klaim VLAN sah.
            (f"{base}.{PON_IFINDEX}.4.0.100", 100),
        ],
    }

    result = await _driver(rows).fetch_provisioning()
    by_onu = {entry.onu_id: entry for entry in result.onus}

    assert by_onu[3].vlan_ids == [15]
    assert by_onu[3].vlan_unresolved is True
    assert by_onu[4].vlan_ids == []
    assert by_onu[4].vlan_unresolved is True
    assert result.vlan_rows_decoded == 1
