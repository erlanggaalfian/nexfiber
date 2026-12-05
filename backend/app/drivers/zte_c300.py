"""Driver ZTE ZXA10 C300.

Perintah CLI dan OID SNMP C300 sama dengan C320 (terverifikasi
read-only di OLT SBI 2026-10-24 dan OLT TGR produksi 2026-12-05),
jadi seluruh perilaku diwarisi ZteGponBaseDriver. Perbedaan yang
sudah diketahui dinyatakan di sini sebagai hook kelas:

- `show version` ditolak sebagai ambiguous command; perintah versi
  yang dipakai `show version-running` (sama seperti basis).
- ifDescr SNMP kosong di C300 produksi, sehingga nama port uplink
  jatuh ke probe kartu (fallback generik di fetch_interfaces);
  IFDESCR_RELIABLE=False menandai keadaan itu untuk pengembangan
  berikutnya.
- Sasis C300 sampai 14 slot: MAX_SLOT=14 diteruskan ke parser
  posisi keluaran perangkat, jadi baris ber-slot di atas 14
  ditolak sebagai mustahil untuk model ini.

Model ZTE berikutnya cukup menambah berkas driver turunan seperti
ini dan satu baris registry, tanpa menyentuh basis.
"""

from app.drivers.zte_c320 import ZteGponBaseDriver


class ZteC300Driver(ZteGponBaseDriver):
    MODEL_NAME = "C300"
    model = "C300"
    IFDESCR_RELIABLE = False
    MAX_SLOT = 14
