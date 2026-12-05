"""Klien GenieACS NBI untuk fitur TR-069 (diadaptasi dari SmartOLT
backend/genieacs.php yang berjalan produksi di server yang sama).

Semua akses NBI server-side saja: NBI GenieACS tidak punya auth bawaan
(CVE-2025-56015), URL NBI tidak pernah dikirim ke browser. Kegagalan
transport/HTTP menjadi AcsError jujur, bukan daftar kosong karangan.

Pola kirim parameter mengikuti pengalaman SmartOLT di perangkat nyata:
- edit PPP/WLAN per-field task terpisah (satu batch besar ditolak utuh
  cpeFault 9003 bila satu parameter tidak didukung firmware);
- edit generik satu task setParameterValues (loop N task kehilangan
  field di tengah jalan saat device lambat menjawab).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from urllib.parse import quote, urlparse

import httpx

from app.core.exceptions import DriverError

DEFAULT_NBI_URL = "http://127.0.0.1:7559"
# URL CWMP yang dilihat ONU: operator mengisinya di pengaturan TR-069
# (alamat publik ACS); bawaan loopback hanya penanda belum diatur.
DEFAULT_CWMP_URL = "http://127.0.0.1:7547"

_SERIAL_RE = re.compile(r"[^A-Za-z0-9_-]")


class AcsError(DriverError):
    """GenieACS tidak terjangkau atau menolak permintaan NBI.

    transient=True untuk kegagalan sesaat (transport/timeout/5xx
    NBI) yang layak di-retry worker; penolakan deterministik
    (4xx, path/nilai tidak sah) tetap permanen. Tanpa pembedaan
    ini kegagalan per-field sesaat menutup job set-params permanen
    padahal percobaan berikutnya bisa berhasil (putaran 44 C-P3).
    """

    def __init__(self, message: str, *, transient: bool = False,
                 status: int | None = None):
        super().__init__(message)
        self.transient = transient
        # Status HTTP NBI bila galatnya dari respons HTTP: pemanggil
        # yang membedakan "tidak ditemukan" (404 pada ambil device
        # langsung) dari NBI rusak tidak perlu mem-parse pesan.
        self.status = status


def _clean_serial(serial: str) -> str:
    return _SERIAL_RE.sub("", serial or "")


def alt_serial(serial: str) -> str:
    """Huawei GPON HWTCxxxx tampil di TR-069 sebagai hex 48575443xxxx."""
    m = re.match(r"^HWTC([A-F0-9]+)$", serial, re.IGNORECASE)
    if not m:
        return ""
    return "HWTC".encode().hex().upper() + m.group(1).upper()


def vendor_serial(serial: str) -> str:
    """Kebalikan alt_serial: hex ACS 48575443xxxx kembali ke HWTCxxxx."""
    m = re.match(r"^48575443([A-F0-9]+)$", serial or "", re.IGNORECASE)
    if not m:
        return ""
    return "HWTC" + m.group(1).upper()


def tree_get(device: dict, path: str):
    node = device
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    if isinstance(node, dict):
        return node.get("_value")
    return None


def _instances(node) -> list[tuple[str, dict]]:
    """Instance numerik sebuah objek TR-069 (kunci '_' adalah metadata).

    Hanya kunci digit yang instance sungguhan: kunci lain (metadata
    tanpa garis bawah, sisa pohon aneh dari ACS) bukan instance dan
    tidak boleh menjadi indeks yang mengalir ke path/index ringkasan.
    """
    if not isinstance(node, dict):
        return []
    out = []
    for key, value in node.items():
        # Digit ASCII berbatas: isdigit menerima digit Unicode
        # non-desimal (mis. superscript) yang int() tolak, dan
        # string digit raksasa meledakkan int() batas 4300 digit —
        # kunci aneh dari pohon ACS rusak tidak boleh menggagalkan
        # ringkasan device, ia cukup dilewati sebagai bukan instance.
        if not isinstance(key, str) or not key.isascii() \
                or not key.isdigit() or len(key) > 6 \
                or not isinstance(value, dict):
            continue
        out.append((key, value))
    return sorted(out, key=lambda kv: int(kv[0]))


DEVICES_CACHE_TTL_S = 20.0
_devices_cache: dict[tuple, tuple[float, list[dict]]] = {}
_devices_locks: dict[tuple, asyncio.Lock] = {}
_faults_cache: dict[tuple, tuple[float, int, list[dict]]] = {}
_faults_locks: dict[tuple, asyncio.Lock] = {}


def _devices_lock(key: tuple) -> asyncio.Lock:
    lock = _devices_locks.get(key)
    if lock is None:
        lock = _devices_locks[key] = asyncio.Lock()
    return lock


def _faults_lock(key: tuple) -> asyncio.Lock:
    lock = _faults_locks.get(key)
    if lock is None:
        lock = _faults_locks[key] = asyncio.Lock()
    return lock


class GenieAcsClient:
    def __init__(self, base_url: str = DEFAULT_NBI_URL,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._transport = transport

    async def _request(self, method: str, path: str, body=None,
                       timeout: float = 10.0):
        _status, payload = await self._request_status(
            method, path, body, timeout=timeout)
        return payload

    async def _request_status(self, method: str, path: str, body=None,
                              timeout: float = 10.0):
        # Port di luar rentang lolos parse httpx tetapi meledak
        # OverflowError saat connect (bukan HTTPError/InvalidURL):
        # tolak di sini sebagai keadaan ACS tidak diketahui.
        try:
            port = httpx.URL(self._base).port
        except httpx.InvalidURL as exc:
            raise AcsError(
                "URL GenieACS NBI tidak valid; periksa pengaturan TR-069") from exc
        if port is not None and not (1 <= port <= 65535):
            raise AcsError(
                "URL GenieACS NBI tidak valid; periksa pengaturan TR-069")
        try:
            # trust_env=False: NBI adalah layanan internal server-side;
            # proxy env proses (HTTP_PROXY/NO_PROXY) tidak boleh
            # merutekan atau mematahkan panggilan ini. httpx membaca
            # NO_PROXY saat konstruksi klien dan entri IPv6 berkurung
            # di env membuat konstruksinya melempar InvalidURL sebelum
            # permintaan apa pun (terbukti di lingkungan tes putaran 43).
            async with httpx.AsyncClient(
                    base_url=self._base, timeout=timeout,
                    transport=self._transport, trust_env=False) as client:
                resp = await client.request(method, path, json=body)
        except (httpx.InvalidURL, OverflowError) as exc:
            # URL NBI tersimpan rusak (port di luar rentang dsb.):
            # keadaan ACS tidak diketahui secara jujur, bukan 500.
            raise AcsError(
                "URL GenieACS NBI tidak valid; periksa pengaturan TR-069") from exc
        except httpx.HTTPError as exc:
            raise AcsError(
                f"GenieACS NBI tidak terjangkau: {type(exc).__name__}",
                transient=True) from exc
        if 300 <= resp.status_code < 400:
            # Redirect bukan bukti permintaan diproses NBI: proxy di
            # depan NBI yang menjawab 301/302 membuat task tidak
            # pernah dibuat, tetapi status <400 sebelumnya dibaca
            # sukses terkirim. Keadaan ACS tidak diketahui, sesaat.
            raise AcsError(
                f"GenieACS NBI menjawab redirect HTTP {resp.status_code} "
                f"untuk {method} {path}; periksa layanan GenieACS",
                transient=True, status=resp.status_code)
        if resp.status_code >= 400:
            raise AcsError(
                f"GenieACS NBI menjawab HTTP {resp.status_code} untuk {method} {path}",
                transient=resp.status_code >= 500, status=resp.status_code)
        if not resp.content:
            return resp.status_code, ""
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, resp.text

    @staticmethod
    def _require_dict_list(data, what: str) -> list[dict]:
        """Balasan daftar NBI wajib JSON array berisi objek.

        HTTP 200 berbody bukan JSON (halaman galat proxy, layanan lain
        di port NBI) atau array berisi bukan objek sebelumnya dibaca
        sebagai daftar kosong: status ACS menampilkan nol device dan
        nol fault seolah ACS sehat, dan daftar kosong itu ikut
        ter-cache. Bentuk tak dikenal adalah keadaan ACS tidak
        diketahui (AcsError), bukan bukti tidak ada device/fault."""
        if not isinstance(data, list) or any(
                not isinstance(item, dict) for item in data):
            raise AcsError(
                f"Balasan GenieACS NBI untuk {what} bentuknya tidak "
                "dikenal; periksa layanan GenieACS",
                transient=True)
        return data

    async def list_devices(self) -> list[dict]:
        # Cache bersama status/list_devices/list_faults (putaran 44
        # E-15): daftar device penuh diunduh sekali per TTL, bukan
        # per endpoint per permintaan. Kunci memuat identitas
        # transport supaya klien tes bertransport berbeda tidak
        # berbagi cache; produksi (transport None) berbagi per URL.
        key = (self._base, id(self._transport) if self._transport else None)
        entry = _devices_cache.get(key)
        if entry is not None and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S:
            return entry[1]
        async with _devices_lock(key):
            entry = _devices_cache.get(key)
            if entry is not None \
                    and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S:
                return entry[1]
            proj = ("InternetGatewayDevice.DeviceInfo.Manufacturer,"
                    "InternetGatewayDevice.DeviceInfo.ModelName,"
                    "InternetGatewayDevice.DeviceInfo.ProductClass,"
                    "InternetGatewayDevice.DeviceInfo.SerialNumber,"
                    "InternetGatewayDevice.DeviceInfo.SoftwareVersion,"
                    "InternetGatewayDevice.ManagementServer.ConnectionRequestURL,"
                    "Device.ManagementServer.ConnectionRequestURL,"
                    "VirtualParameters.OpticalPower,_lastInform,_registered")
            data = await self._request(
                "GET", f"/devices/?query={quote(json.dumps({}))}&projection={proj}")
            devices = self._require_dict_list(data, "daftar device")
            _devices_cache[key] = (time.monotonic(), devices)
            return devices

    async def get_device(self, device_id: str,
                         timeout: float = 10.0) -> dict | None:
        q = quote(json.dumps({"_id": device_id}))
        try:
            data = await self._request(
                "GET", f"/devices/?query={q}", timeout=timeout)
        except AcsError as exc:
            # 404 = device memang tidak ada (bukti bersih ketiadaan,
            # sama seperti array kosong); galat lain tetap galat.
            if exc.status == 404:
                return None
            raise
        # Array kosong = device memang tidak ada; bentuk lain adalah
        # balasan NBI rusak dan tidak boleh menyamar sebagai "device
        # belum terdaftar" (panel dan job ACS akan menyimpulkan ONU
        # tidak inform padahal ACS-nya yang tidak terbaca).
        rows = self._require_dict_list(data, "device")
        return rows[0] if rows else None

    def serial_matches(self, serial: str, raw: dict | None) -> bool:
        """Device ACS ini benar milik nomor seri ONU tersebut?

        Serial device dibaca dari DeviceInfo.SerialNumber; _id GenieACS
        (OUI-ProductClass-Serial) jadi cadangan bila parameter belum
        terisi. Bentuk hex Huawei (alt_serial) ikut dicocokkan dua arah.
        Tanpa kecocokan serial penuh, id device tidak boleh dipercaya:
        sesudah replace ONU, device lama masih terdaftar di ACS dan
        aksi reboot/set-params tidak boleh mengenainya.
        """
        if not raw:
            return False
        want = {_clean_serial(serial)}
        alt = alt_serial(serial)
        if alt:
            want.add(_clean_serial(alt))
        want.discard("")
        if not want:
            return False
        for root in ("InternetGatewayDevice", "Device"):
            got = tree_get(raw, f"{root}.DeviceInfo.SerialNumber")
            if got:
                got_clean = _clean_serial(str(got))
                if got_clean in want or _clean_serial(alt_serial(str(got))) in want:
                    return True
                return False
        device_id = str(raw.get("_id") or "").upper()
        # Kecocokan token persis pada segmen serial _id
        # (OUI-ProductClass-Serial), bukan substring bebas:
        # substring meloloskan serial yang lebih panjang yang
        # kebetulan memuat serial ONU ini (mis. serial "12345678"
        # di dalam "XX123456789"), dan id device itu dipakai
        # untuk aksi tulis ke perangkat pelanggan lain
        # (putaran 51). Segmen serial adalah sisa sesudah dua
        # pemisah pertama; _id tanpa pemisah dibandingkan utuh.
        # Bentuk yang tidak dikenali gagal tertutup (False).
        parts = device_id.split("-", 2)
        serial_segment = parts[2] if len(parts) == 3 else device_id
        return any(w and w.upper() == serial_segment for w in want)

    def pppoe_matches(self, pppoe_username: str | None,
                      raw: dict | None) -> bool:
        """Device ACS ini memegang nama pengguna PPPoE ONU tersebut?

        Cadangan identitas ketiga sesudah serial dan IP manajemen:
        nama pengguna PPPoE unik per pelanggan dan diketahui dari
        sinkron CLI, jadi kecocokan persis membuktikan device ini
        milik ONU yang sama walau serial pabriknya berbeda dan IP
        manajemennya belum tersimpan.
        """
        if not pppoe_username or not raw:
            return False
        for entry in device_summary(raw).get("ppp") or []:
            if entry.get("username") == pppoe_username:
                return True
        return False

    def pppoe_conflicts(self, pppoe_username: str | None,
                        raw: dict | None) -> bool:
        """Device ini terbukti milik pelanggan PPPoE lain?

        Kebalikan pppoe_matches yang hanya True pada bukti positif
        bertentangan: nama pengguna PPPoE ONU diketahui, device
        memuat sekurang-kurangnya satu nama pengguna PPP, dan tidak
        satu pun cocok. Device tanpa nama pengguna termuat (belum
        di-refresh, WAN DHCP) tidak berkonflik: ketiadaan bukti
        bukan bukti kepemilikan lain. Dipakai cadangan IP
        manajemen: IP sewa DHCP bisa berpindah ke ONU lain sesudah
        device lama hilang dari ACS, dan satu-satunya device
        ber-host IP itu lalu adalah milik pelanggan lain; tanpa
        penolakan ini reboot/set-params panel ONU lama mengenai
        pelanggan yang salah.
        """
        if not pppoe_username or not raw:
            return False
        usernames = [entry.get("username")
                     for entry in device_summary(raw).get("ppp") or []]
        usernames = [name for name in usernames if name]
        return bool(usernames) and pppoe_username not in usernames

    def ip_matches(self, mgmt_ip: str | None, raw: dict | None) -> bool:
        """Device ACS ini berada di IP manajemen ONU tersebut?

        Cadangan identitas untuk ONT yang serial pabriknya tidak
        berhubungan dengan serial GPON di OLT (terbukti live
        2026-12-05: F660 serial ZTENQCPG2G19054 untuk OLT serial
        ZTEGC18DB646). Host ConnectionRequestURL harus persis IP
        manajemen ONU dari sinkron OLT; IP manajemen unik per ONU
        di VLAN manajemen, jadi kecocokan host adalah bukti kuat.
        """
        if not mgmt_ip or not raw:
            return False
        for root in ("InternetGatewayDevice", "Device"):
            url = tree_get(raw, f"{root}.ManagementServer.ConnectionRequestURL")
            if url:
                host = str(url).split("://", 1)[-1].split("/")[0].split(":")[0]
                return host == mgmt_ip
        return False

    # Batas waktu TOTAL satu pencarian device: tiap permintaan NBI
    # sendiri berbatas 10 detik, tetapi pencarian menjalankan
    # belasan permintaan berurutan (kandidat serial, dua akar
    # query, suffix, IP manajemen), jadi NBI yang menerima koneksi
    # tetapi tidak pernah menjawab menahan jalur pemanggil
    # (panel TR-069, resolusi job ACS) sampai dua menit lebih.
    # Pola yang sama dengan derive berbatas 2 detik di Detail ONU
    # (ea76f5a): pencarian yang kehabisan anggaran menjawab
    # AcsError sesaat (keadaan ACS tidak diketahui, job di-retry),
    # bukan None yang menyamar sebagai "belum terdaftar".
    FIND_DEVICE_BUDGET_S = 30.0

    # Memo raw terverifikasi pencarian terakhir (putaran 72 E):
    # find_device_id memverifikasi pohon kandidat sebelum
    # mengembalikan id-nya; pemanggil yang butuh pohon yang sama
    # (_verified_device) mengambilnya dari memo ini alih-alih
    # membayar get_device kedua. Memo per instance klien (satu
    # resolusi memakai satu klien), TTL pendek hanya menutup
    # rangkaian resolusi yang sama.
    _RAW_MEMO_TTL_S = 15.0

    def _memoize_raw(self, device_id: str, raw: dict) -> None:
        memo = getattr(self, "_raw_memo", None)
        if memo is None:
            memo = self._raw_memo = {}
        memo[device_id] = (time.monotonic(), raw)

    def verified_raw(self, device_id: str) -> dict | None:
        """Raw terverifikasi pencarian baru-baru ini, atau None."""
        memo = getattr(self, "_raw_memo", None) or {}
        entry = memo.get(device_id)
        if entry is None or time.monotonic() - entry[0] > self._RAW_MEMO_TTL_S:
            return None
        return entry[1]

    async def find_device_id(self, serial: str,
                             mgmt_ip: str | None = None,
                             pppoe_username: str | None = None,
                             budget_s: float | None = None,
                             allow_stale_refresh: bool = True) -> str | None:
        """Id device ACS milik serial/IP/PPPoE ini, terverifikasi.

        allow_stale_refresh False melewati cabang refresh subtree
        WAN device basi: cabang itu mengirim POST refreshObject ke
        hingga 15 CPE lain, efek samping tulis yang tidak boleh
        dipicu jalur GET panel (putaran 72 E). Jalur job dan derive
        tetap mengizinkannya.
        """
        serial = _clean_serial(serial)
        if not serial:
            return None
        budget = self.FIND_DEVICE_BUDGET_S if budget_s is None else budget_s
        deadline = time.monotonic() + max(budget, 0.0)

        def _remaining() -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                exc = AcsError(
                    "Pencarian device GenieACS melewati batas waktu; "
                    "keadaan ACS tidak diketahui, coba lagi",
                    transient=True)
                # Penanda supaya penangkap galat strategi di bawah
                # meneruskan galat anggaran ini apa adanya, bukan
                # mencatatnya lalu melanjutkan strategi berikutnya
                # yang anggaran waktunya sudah habis juga.
                exc.budget_exceeded = True  # type: ignore[attr-defined]
                raise exc
            return min(left, 10.0)
        candidates = [serial]
        alt = alt_serial(serial)
        if alt and alt != serial:
            candidates.append(alt)
        # Kejujuran pencarian (putaran 52): kegagalan satu strategi
        # karena NBI rusak (transport/5xx/bentuk balasan tak dikenal)
        # dicatat, strategi cadangan tetap dicoba, dan device yang
        # terverifikasi dari strategi mana pun tetap menang. Tetapi
        # pencarian yang berakhir tanpa temuan PADAHAL ada strategi
        # yang tidak terbaca bukanlah bukti "belum terdaftar":
        # galatnya diteruskan supaya panel/job menjawab ACS tidak
        # terbaca dan job di-retry, bukan menyimpulkan ONU belum
        # inform. Bukti bersih tidak ditemukan adalah 404 ambil
        # langsung, daftar query kosong, dan kandidat yang serial/IP
        # penuhnya terbukti bukan milik ONU ini.
        search_error: AcsError | None = None

        def _note_error(exc: AcsError) -> None:
            nonlocal search_error
            if search_error is None or (
                    exc.transient and not search_error.transient):
                search_error = exc

        async def _query_rows(path: str, what: str) -> list[dict]:
            try:
                data = await self._request(
                    "GET", path, timeout=_remaining())
                return self._require_dict_list(data, what)
            except AcsError as exc:
                if getattr(exc, "budget_exceeded", False):
                    raise
                _note_error(exc)
                return []

        async def _verified_raw(device_id: str) -> dict | None:
            try:
                return await self.get_device(
                    device_id, timeout=_remaining())
            except AcsError as exc:
                if getattr(exc, "budget_exceeded", False):
                    raise
                _note_error(exc)
                return None

        # Fase serial satu query gabungan (putaran 72 E): bentuk
        # lama menembak get_device(serial) per kandidat (query
        # _id == serial polos, yang tidak pernah cocok karena _id
        # GenieACS berbentuk OUI-ProductClass-Serial) lalu query
        # SerialNumber per kandidat per akar, sampai 6 GET sebelum
        # cadangan suffix. Satu query $or atas kedua akar dengan
        # $in kandidat menggantikannya; kasus SerialNumber belum
        # terisi tetap ditutup cadangan suffix di bawah. Hasil
        # query projection hanya membawa _id: verifikasi serial
        # penuh device-nya sebelum dipercaya, sama seperti jalur
        # suffix. Query SerialNumber seharusnya eksak, tetapi
        # jawaban ACS tidak boleh dipercaya buta untuk aksi tulis
        # ke perangkat.
        serial_q = quote(json.dumps({"$or": [
            {f"{root}.DeviceInfo.SerialNumber._value":
                 {"$in": candidates}}
            for root in ("InternetGatewayDevice", "Device")]}))
        verified: list[tuple[int, str, dict]] = []
        for row in await _query_rows(
                f"/devices/?query={serial_q}&projection=_id",
                "pencarian serial"):
            candidate = str(row.get("_id") or "")
            if not candidate:
                continue
            raw = await _verified_raw(candidate)
            if raw is None or not self.serial_matches(serial, raw):
                continue
            # Prioritas bentuk lama dipertahankan deterministik:
            # kecocokan serial langsung mengalahkan kecocokan
            # bentuk alt, urutan _id memutus seri.
            rank = 2
            for root in ("InternetGatewayDevice", "Device"):
                got = tree_get(raw, f"{root}.DeviceInfo.SerialNumber")
                if not got:
                    continue
                got_clean = _clean_serial(str(got))
                if got_clean == serial:
                    rank = 0
                    break
                if got_clean in candidates \
                        or _clean_serial(alt_serial(str(got))) == serial:
                    rank = min(rank, 1)
            verified.append((rank, candidate, raw))
        if verified:
            verified.sort(key=lambda item: (item[0], item[1]))
            self._memoize_raw(verified[0][1], verified[0][2])
            return verified[0][1]
        # Cadangan terakhir: kandidat dari 8 karakter ekor nomor seri
        # pada _id, tetapi kandidat hanya diterima sesudah serial penuh
        # device terbukti cocok. Kecocokan substring saja bisa mengenai
        # device pelanggan lain yang ekor serialnya sama. Kegagalan
        # jalur suffix tidak menutup cadangan IP manajemen di bawah.
        suffix = serial[-8:].upper()
        for dev in await _query_rows("/devices/?projection=_id", "daftar device"):
            candidate = str(dev.get("_id", ""))
            if candidate and suffix in candidate.upper():
                raw = await _verified_raw(candidate)
                if raw is not None and self.serial_matches(serial, raw):
                    self._memoize_raw(candidate, raw)
                    return candidate
        # Cadangan IP manajemen: serial pabrik sebagian ONT (ZTE
        # F660) tidak berhubungan dengan serial GPON, jadi pencarian
        # serial tidak akan pernah menemukan device-nya. Host
        # ConnectionRequestURL device harus persis IP manajemen ONU.
        if mgmt_ip:
            # Kumpulkan SEMUA device ber-host IP manajemen ini:
            # alamat manajemen privat bisa dipakai ulang antar-OLT,
            # jadi dua device ber-IP sama berarti bukti IP tidak
            # lagi menentukan satu device. Memilih yang pertama
            # bisa mengarahkan reboot/set-params ke pelanggan lain;
            # ambigu dijawab None (panel jujur belum terdaftar).
            ip_found: list[tuple[str, dict]] = []
            q = quote(json.dumps({"$or": [
                {f"{root}.ManagementServer.ConnectionRequestURL._value":
                     {"$regex": f"://{mgmt_ip}[:/]"}}
                for root in ("InternetGatewayDevice", "Device")]}))
            rows = await _query_rows(
                f"/devices/?query={q}&projection=_id", "pencarian IP manajemen")
            for dev in rows:
                candidate = str(dev.get("_id") or "")
                if not candidate \
                        or candidate in [c for c, _r in ip_found]:
                    continue
                raw = await _verified_raw(candidate)
                if raw is not None and self.ip_matches(mgmt_ip, raw) \
                        and not self.pppoe_conflicts(pppoe_username, raw):
                    ip_found.append((candidate, raw))
            if len(ip_found) == 1:
                self._memoize_raw(ip_found[0][0], ip_found[0][1])
                return ip_found[0][0]
        # Cadangan nama pengguna PPPoE: serial pabrik tidak
        # berhubungan dan IP manajemen belum tersimpan (id device
        # terhapus + IP sewa DHCP belum terderive, kasus ONU 621
        # 2026-12-05) membuat dua cadangan di atas tidak pernah
        # menemukan device-nya. Nama pengguna PPPoE unik per
        # pelanggan dan diketahui dari sinkron CLI, jadi kecocokan
        # tunggal adalah bukti identitas yang kuat; ambigu dijawab
        # None sama seperti cadangan IP.
        if pppoe_username:
            # Sembilan path Username dalam satu query $or (putaran
            # 72 E): bentuk lama menembak 9 GET berurutan untuk
            # himpunan kandidat yang sama.
            q = quote(json.dumps({"$or": [
                {"InternetGatewayDevice.WANDevice.1"
                 f".WANConnectionDevice.{wcd}"
                 f".WANPPPConnection.{idx}.Username._value":
                     pppoe_username}
                for wcd in (1, 2, 3) for idx in (1, 2, 3)]}))
            user_candidates: list[str] = []
            for dev in await _query_rows(
                    f"/devices/?query={q}&projection=_id",
                    "pencarian nama pengguna PPPoE"):
                candidate = str(dev.get("_id") or "")
                if candidate and candidate not in user_candidates:
                    user_candidates.append(candidate)
            if len(user_candidates) == 1:
                # Jalur ini tidak memverifikasi pohon (sama seperti
                # bentuk lama): tidak ada memo raw, pemanggil yang
                # butuh pohon mengambil dan memverifikasinya sendiri.
                return user_candidates[0]
            if not user_candidates and allow_stale_refresh:
                # Pohon device lama bisa belum memuat Username
                # (parameter belum pernah di-refresh, kasus F660
                # ONU 621): query di atas tidak menemukannya.
                # Device yang koneksi PPP-nya terbaca (IP eksternal
                # ada) tetapi Username-nya belum termuat di-refresh
                # subtree WAN-nya sekali (maks 15 device; terukur
                # 12 device basi di ACS produksi 2026-12-05), lalu
                # Username dibaca ulang dari pohon penuhnya.
                proj_paths = []
                for wcd in (1, 2):
                    for idx in (1, 2):
                        base = ("InternetGatewayDevice.WANDevice.1"
                                f".WANConnectionDevice.{wcd}"
                                f".WANPPPConnection.{idx}")
                        proj_paths += [f"{base}.Username",
                                       f"{base}.ExternalIPAddress"]
                rows = await _query_rows(
                    "/devices/?projection=_id," + ",".join(proj_paths),
                    "daftar device untuk refresh nama pengguna")
                stale: list[str] = []
                for dev in rows:
                    candidate = str(dev.get("_id") or "")
                    if not candidate:
                        continue
                    summary = device_summary(dev)
                    ppp = summary.get("ppp") or []
                    if any(e.get("external_ip") for e in ppp) and \
                            not any(e.get("username") for e in ppp):
                        stale.append(candidate)
                matched: list[tuple[str, dict]] = []
                for candidate in stale[:15]:
                    # Timeout refresh mengikuti sisa anggaran
                    # pencarian: bentuk lama memakai timeout task
                    # baku 15 detik tanpa sisa anggaran, jadi satu
                    # refresh bisa melewati anggaran pemanggil
                    # (panel 8 detik) belasan detik. _remaining
                    # melempar galat anggaran yang diteruskan apa
                    # adanya, bukan ditelan sebagai kegagalan
                    # refresh biasa.
                    timeout = _remaining()
                    try:
                        await self.refresh(
                            candidate, "InternetGatewayDevice.WANDevice",
                            timeout=timeout)
                    except AcsError:
                        continue
                    raw = await _verified_raw(candidate)
                    if raw is not None and self.pppoe_matches(
                            pppoe_username, raw):
                        matched.append((candidate, raw))
                if len(matched) == 1:
                    self._memoize_raw(matched[0][0], matched[0][1])
                    return matched[0][0]
        if search_error is not None:
            raise search_error
        return None

    async def _task(self, device_id: str, task: dict, timeout: float = 15.0) -> bool:
        """Kirim task; kembalikan True bila task hanya TERANTRE.

        NBI GenieACS menjawab 202 bila connection request tidak
        menghasilkan sesi (perangkat tidak menjawab) dan task baru
        menunggu inform berikutnya; 200 berarti task tereksekusi
        dalam sesi itu. Keduanya bukan kegagalan, tetapi hanya 200
        yang boleh dilaporkan sebagai perintah terkirim.
        """
        status, _payload = await self._request_status(
            "POST",
            f"/devices/{quote(device_id, safe='')}/tasks?connection_request",
            task, timeout=timeout)
        return status == 202

    async def set_params(self, device_id: str, param_values: dict,
                         timeout: float = 15.0):
        """param_values: {path: (value, xsd_type)} dalam satu task."""
        values = [[path, val, typ] for path, (val, typ) in param_values.items()]
        return await self._task(
            device_id,
            {"name": "setParameterValues", "parameterValues": values},
            timeout=timeout)

    async def _has_pending_task(self, device_id: str, name: str,
                                object_name: str | None = None) -> bool:
        """True bila task bernama sama sudah terantre untuk device ini.

        Penjaga idempotensi reboot/reset pabrik (putaran 38): POST
        task yang timeout di sisi klien bisa saja sudah diterima NBI
        (task dibuat sebelum connection request menunggu sesi), dan
        retry job lalu membuat task kedua yang sama. Untuk reset
        pabrik, task kedua yang terantre akan mengeksekusi reset lagi
        sesudah perangkat inform kembali dan bisa menghapus
        konfigurasi yang baru dipasang sesudah reset pertama. Daftar
        task pending adalah bukti server-side-nya. Daftar tidak
        terbaca BUKAN bukti tidak ada duplikat: menjawab False di
        sana membuat retry mengirim reset kedua tepat pada keadaan
        NBI sedang bermasalah. Galat diteruskan sebagai AcsError
        sesaat supaya job dicoba lagi, bukan lanjut kirim.

        `object_name` menyempitkan kecocokan ke task addObject untuk
        objek yang sama (putaran 74): task addObject PortMapping
        yang masih terantre tidak boleh membuat addObject Rule ACL
        ikut tertahan, dan sebaliknya.
        """
        q = quote(json.dumps({"device": device_id}))
        data = await self._request("GET", f"/tasks/?query={q}")
        if not isinstance(data, list):
            raise AcsError(
                "Balasan GenieACS NBI untuk daftar task bentuknya "
                "tidak dikenal; periksa layanan GenieACS",
                transient=True)
        return any(isinstance(t, dict) and t.get("name") == name
                   and (object_name is None
                        or t.get("objectName") == object_name)
                   for t in data)

    async def add_object_once(self, device_id: str,
                              object_name: str) -> str:
        """addObject tanpa duplikat antre: "sent", "queued", "pending".

        Alur multi-langkah (buat instance lalu isi fieldnya) tidak
        boleh mengantrekan addObject kedua selagi yang pertama
        belum tereksekusi: inform berikutnya membuat instance
        yatim ganda. "pending" berarti task yang sama sudah ada di
        antrean ACS; pemanggil menunggu lewat retry job, bukan
        mengirim task baru.
        """
        if await self._has_pending_task(device_id, "addObject",
                                        object_name):
            return "pending"
        queued = await self.add_object(device_id, object_name)
        return "queued" if queued else "sent"

    async def reboot(self, device_id: str):
        if await self._has_pending_task(device_id, "reboot"):
            return True
        return await self._task(device_id, {"name": "reboot"})

    async def factory_reset(self, device_id: str):
        if await self._has_pending_task(device_id, "factoryReset"):
            return True
        return await self._task(device_id, {"name": "factoryReset"})

    async def refresh(self, device_id: str, object_name: str = "",
                      timeout: float = 15.0):
        return await self._task(
            device_id, {"name": "refreshObject", "objectName": object_name},
            timeout=timeout)

    async def refresh_interfaces(self, device_id: str):
        return await self._task(
            device_id,
            {"name": "refreshObject",
             "objectName": "InternetGatewayDevice.WANDevice"})

    async def add_object(self, device_id: str, object_name: str):
        _require_igd_path(object_name)
        return await self._task(
            device_id, {"name": "addObject", "objectName": object_name},
            timeout=45.0)

    async def delete_object(self, device_id: str, object_name: str):
        _require_igd_path(object_name, allow_instance=True)
        return await self._task(
            device_id, {"name": "deleteObject", "objectName": object_name},
            timeout=45.0)

    async def delete_device(self, device_id: str):
        return await self._request(
            "DELETE", f"/devices/{quote(device_id, safe='')}")

    async def faults(self, limit: int = 50) -> list[dict]:
        # Cache berbagi antar-limit dengan TTL yang sama seperti
        # daftar device (E-01, diperluas putaran 57): halaman
        # Settings TR-069 memuat status (faults 5000 untuk hitungan)
        # dan daftar faults (50/1000) dalam jendela polling yang
        # sama, dan cache per-limit lama mengunduh daftar yang sama
        # dua kali. Satu entri per transport menyimpan unduhan
        # terbesar yang masih segar; permintaan lebih kecil dilayani
        # awalan daftar itu (urutan NBI deterministik, awalan
        # unduhan besar adalah hasil limit kecil yang sama, pola
        # potong yang sudah dipakai list_faults ter-scope).
        # Permintaan lebih besar dari entri segar tetap mengunduh
        # ulang. Kegagalan NBI tidak di-cache dan tidak diganti
        # daftar kosong atau data basi: AcsError diteruskan supaya
        # pemanggil menandai ACS tidak terjangkau secara jujur.
        limit_int = int(limit)
        key = (self._base,
               id(self._transport) if self._transport else None)
        entry = _faults_cache.get(key)
        if entry is not None \
                and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S \
                and entry[1] >= limit_int:
            return entry[2][:limit_int]
        async with _faults_lock(key):
            entry = _faults_cache.get(key)
            if entry is not None \
                    and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S \
                    and entry[1] >= limit_int:
                return entry[2][:limit_int]
            q = quote(json.dumps({}))
            data = await self._request(
                "GET", f"/faults/?query={q}&limit={limit_int}")
            faults = self._require_dict_list(data, "daftar fault")
            _faults_cache[key] = (time.monotonic(), limit_int, faults)
            return faults

    async def health(self) -> dict:
        """Tiga layanan GenieACS + hitungan device dari NBI.

        Host probe mengikuti host NBI yang dikonfigurasi (self._base):
        GenieACS yang berjalan di host lain tidak boleh dilaporkan
        down hanya karena port loopback lokal kosong, dan sebaliknya
        layanan lokal lain di port yang sama tidak boleh menyamar
        GenieACS sehat. Port NBI mengikuti base_url; CWMP/FS adalah
        port baku GenieACS pada host yang sama."""
        parsed = urlparse(self._base)
        scheme = parsed.scheme or "http"
        host = parsed.hostname or "127.0.0.1"
        port_invalid = False
        try:
            nbi_port = parsed.port or 7559
        except ValueError:
            # Port terkonfigurasi di luar rentang: NBI yang
            # dikonfigurasi tidak bisa diprobe. Jatuh ke port baku
            # 7559 membuat layanan GenieACS lain di port itu tampil
            # "running" untuk konfigurasi yang rusak (terbukti di
            # server putaran 51), jadi port baku hanya untuk URL
            # tanpa port. Angka port mentah tetap dilaporkan apa
            # adanya supaya operator melihat konfigurasi rusaknya.
            port_invalid = True
            raw_port = parsed.netloc.rsplit(":", 1)[-1] \
                if ":" in parsed.netloc else ""
            nbi_port = int(raw_port) if raw_port.isdigit() else 7559
        # Tiga probe berjalan paralel (E-15): berurutan, layanan
        # yang mati menahan status sampai 3x timeout 3 detik.
        async def _probe(key: str, name: str, port: int) -> tuple[str, dict]:
            code = 0
            try:
                async with httpx.AsyncClient(
                        timeout=3.0, transport=self._transport,
                        trust_env=False) as client:
                    resp = await client.head(f"{scheme}://{host}:{port}/")
                    code = resp.status_code
            except (httpx.HTTPError, httpx.InvalidURL):
                code = 0
            return key, {"name": name, "port": port,
                         "status": "running" if code > 0 else "down",
                         "http_code": code}

        if port_invalid:
            services = dict(await asyncio.gather(
                _probe("cwmp", "CWMP", 7547),
                _probe("fs", "File Server", 7567)))
            services["nbi"] = {"name": "NBI API", "port": nbi_port,
                               "status": "down", "http_code": 0}
        else:
            services = dict(await asyncio.gather(
                _probe("cwmp", "CWMP", 7547),
                _probe("nbi", "NBI API", nbi_port),
                _probe("fs", "File Server", 7567)))
        devices: list[dict] = []
        nbi_ok = services["nbi"]["status"] == "running"
        if nbi_ok:
            try:
                devices = await self.list_devices()
            except AcsError:
                nbi_ok = False
        # devices disertakan supaya pemanggil (status) tidak
        # mengunduh daftar device yang sama dua kali per permintaan.
        return {"services": services, "nbi_ok": nbi_ok,
                "device_count": len(devices), "devices": devices}


async def add_object_guarded(client, device_id: str,
                             object_name: str) -> str:
    """addObject untuk alur multi-langkah: "sent"/"queued"/"pending".

    Klien nyata memakai add_object_once (penjaga task pending);
    klien tanpa metode itu di kelasnya (fake tes lama) jatuh ke
    add_object biasa dengan pemetaan hasil yang sama. Pemeriksaan
    lewat tipe, bukan atribut instance, supaya MagicMock tidak
    mengarang metode yang tidak ada.
    """
    if getattr(type(client), "add_object_once", None) is not None:
        return await client.add_object_once(device_id, object_name)
    queued = await client.add_object(device_id, object_name)
    return "queued" if queued else "sent"


def _require_igd_path(path: str, *, allow_instance: bool = False) -> None:
    if not path.startswith("InternetGatewayDevice."):
        raise AcsError(f"Path TR-069 tidak valid: {path}")
    if "ManagementServer" in path:
        raise AcsError(f"Path TR-069 tidak valid: {path}")
    last = path.rsplit(".", 1)[-1]
    # deleteObject sah menarget instance (berakhir angka, mis.
    # X_FH_ACL.Rule.2); penjaga nama-field hanya untuk set/add.
    if last.isdigit() and not allow_instance:
        raise AcsError(f"Path TR-069 tidak lengkap (kurang nama field): {path}")


_XSD_INT_RANGES = {
    "xsd:unsignedInt": (0, 4294967295),
    "xsd:int": (-2147483648, 2147483647),
}


def _validate_xsd_int(value: int, typ: str) -> int:
    """Rentang tipe integer XSD: nilai di luar rentang ditolak ACS
    atau perangkat sebagai fault; gagal jujur per field di sini
    lebih baik daripada task yang pasti ditolak (putaran 44 F7)."""
    bounds = _XSD_INT_RANGES.get(typ)
    if bounds is not None and not bounds[0] <= value <= bounds[1]:
        raise ValueError(
            f"Nilai {typ} di luar rentang {bounds[0]}..{bounds[1]}: {value}")
    return value


def _cast(value, cast: str):
    if cast == "int":
        # Sama ketatnya dengan jalur bool: bool dan float pecahan
        # adalah nilai rusak, bukan 1 dan 6 diam-diam (job lama di
        # antrean tidak melewati validator enqueue).
        if isinstance(value, bool):
            raise ValueError(f"Nilai int tidak valid: {value!r}")
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError(f"Nilai int tidak valid: {value!r}")
            return int(value)
        return int(value)
    if cast == "bool":
        # Nilai tak dikenal harus gagal jujur per field, bukan
        # diterjemahkan False diam-diam lalu terkirim ke perangkat
        # (job lama di antrean tidak melewati validator enqueue).
        if value in (True, 1, "1", "true", "True") \
                and not isinstance(value, float):
            return True
        if value in (False, 0, "0", "false", "False") \
                and not isinstance(value, float):
            return False
        raise ValueError(f"Nilai boolean tidak dikenal: {value!r}")
    return value


# Peta field PPP/WLAN dari SmartOLT: kunci UI -> (path, tipe XSD, cast).
# Urutan dict = urutan task (auto_channel sebelum channel, dsb).
PPP_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "connection_type": ("ConnectionType", "xsd:string", "string"),
    "conn_name": ("Name", "xsd:string", "string"),
    "vlan": ("X_HW_VLAN", "xsd:unsignedInt", "int"),
    "max_mru": ("MaxMRUSize", "xsd:unsignedInt", "int"),
    "username": ("Username", "xsd:string", "string"),
    "password": ("Password", "xsd:string", "string"),
    "svc_name": ("PPPoEServiceName", "xsd:string", "string"),
    "trigger": ("ConnectionTrigger", "xsd:string", "string"),
    "nat": ("NATEnabled", "xsd:boolean", "bool"),
    "lcp": ("PPPLCPEcho", "xsd:boolean", "bool"),
    "mac_clone": ("MACAddressOverride", "xsd:boolean", "bool"),
    "dmz": ("X_HW_DMZ.Enable", "xsd:boolean", "bool"),
    "dmz_ip": ("X_HW_DMZ.HostIPAddress", "xsd:string", "string"),
}

WLAN_FIELDS = {
    "ssid": ("SSID", "xsd:string", "string"),
    "enable": ("Enable", "xsd:boolean", "bool"),
    "password": ("PreSharedKey.1.KeyPassphrase", "xsd:string", "string"),
    "security": ("WPAEncryptionModes", "xsd:string", "string"),
    "auto_channel": ("AutoChannelEnable", "xsd:boolean", "bool"),
    "channel": ("Channel", "xsd:unsignedInt", "int"),
    "regulatory_domain": ("RegulatoryDomain", "xsd:string", "string"),
    "ssid_broadcast": ("SSIDAdvertisementEnabled", "xsd:boolean", "bool"),
    "tx_power": ("TransmitPower", "xsd:unsignedInt", "int"),
    "bandwidth": ("X_HW_HT20", "xsd:boolean", "bool"),
    "wireless_mode": ("X_HW_Standard", "xsd:string", "string"),
    "max_devices": ("X_HW_AssociateNum", "xsd:unsignedInt", "int"),
    "mac_filter": ("MACAddressControlEnabled", "xsd:boolean", "bool"),
    "wmm": ("WMMEnable", "xsd:boolean", "bool"),
    "vlan": ("X_HW_VLAN", "xsd:string", "string"),
    "radio_enabled": ("RadioEnabled", "xsd:boolean", "bool"),
    "beacon_type": ("BeaconType", "xsd:string", "string"),
    "standard": ("Standard", "xsd:string", "string"),
}

# Kartu Security (UserInterface X_HW_* Huawei; device lain yang tidak
# punya path ini menjawab gagal per field, jujur per field).
# Base security = InternetGatewayDevice: field UserInterface dan
# X_HW_Security (ACL akses WAN/LAN per layanan, pola halaman device
# ACS; terverifikasi di HG8145V5 2026-12-04).
SECURITY_FIELDS = {
    "ftp_wan": ("X_HW_Security.AclServices.FTPWanEnable", "xsd:boolean", "bool"),
    "ftp_lan": ("X_HW_Security.AclServices.FTPLanEnable", "xsd:boolean", "bool"),
    "http_wan": ("X_HW_Security.AclServices.HTTPWanEnable", "xsd:boolean", "bool"),
    "http_lan": ("X_HW_Security.AclServices.HTTPLanEnable", "xsd:boolean", "bool"),
    "ssh_wan": ("X_HW_Security.AclServices.SSHWanEnable", "xsd:boolean", "bool"),
    "ssh_lan": ("X_HW_Security.AclServices.SSHLanEnable", "xsd:boolean", "bool"),
    "samba_wan": ("X_HW_Security.AclServices.SamBaWanEnable", "xsd:boolean", "bool"),
    "samba_lan": ("X_HW_Security.AclServices.SamBaLanEnable", "xsd:boolean", "bool"),
    "telnet_wan": ("X_HW_Security.AclServices.TELNETWanEnable", "xsd:boolean", "bool"),
    "telnet_lan": ("X_HW_Security.AclServices.TELNETLanEnable", "xsd:boolean", "bool"),
    "icmp_echo": ("X_HW_Security.Dosfilter.IcmpEchoReplyEn", "xsd:boolean", "bool"),
    "firewall_level": ("X_HW_Security.X_HW_FirewallLevel", "xsd:string", "string"),
    "ssh_enable": ("UserInterface.X_HW_CLISSHControl.Enable", "xsd:boolean", "bool"),
    "telnet_access": ("UserInterface.X_HW_CLITelnetAccess.Access", "xsd:boolean", "bool"),
    "telnet_port": ("UserInterface.X_HW_CLITelnetAccess.TelnetPort", "xsd:unsignedInt", "int"),
    "telnet_wan_security": ("UserInterface.X_HW_CLITelnetAccess.X_HW_WanSecurityEnable", "xsd:boolean", "bool"),
    "cli_username": ("UserInterface.X_HW_CLIUserInfo.1.Username", "xsd:string", "string"),
    "cli_password": ("UserInterface.X_HW_CLIUserInfo.1.Userpassword", "xsd:string", "string"),
    "web_user_enable": ("UserInterface.X_HW_WebUserInfo.1.Enable", "xsd:boolean", "bool"),
    "web_user_name": ("UserInterface.X_HW_WebUserInfo.1.UserName", "xsd:string", "string"),
    "web_user_password": ("UserInterface.X_HW_WebUserInfo.1.Password", "xsd:string", "string"),
    "web_admin_enable": ("UserInterface.X_HW_WebUserInfo.2.Enable", "xsd:boolean", "bool"),
    "web_admin_name": ("UserInterface.X_HW_WebUserInfo.2.UserName", "xsd:string", "string"),
    "web_admin_password": ("UserInterface.X_HW_WebUserInfo.2.Password", "xsd:string", "string"),
}

LAN_DHCP_FIELDS = {
    "dhcp_enable": ("DHCPServerEnable", "xsd:boolean", "bool"),
    "dhcp_start": ("MinAddress", "xsd:string", "string"),
    "dhcp_end": ("MaxAddress", "xsd:string", "string"),
    "lease_time": ("DHCPLeaseTime", "xsd:int", "int"),
    "dns_servers": ("DNSServers", "xsd:string", "string"),
    "domain_name": ("DomainName", "xsd:string", "string"),
    "lan_ip": ("IPInterface.1.IPInterfaceIPAddress", "xsd:string", "string"),
    "lan_subnet": ("IPInterface.1.IPInterfaceSubnetMask", "xsd:string", "string"),
}

LAN_PORT_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "max_bit_rate": ("MaxBitRate", "xsd:string", "string"),
    "duplex_mode": ("DuplexMode", "xsd:string", "string"),
    "l3_enable": ("X_HW_L3Enable", "xsd:boolean", "bool"),
    "flow_control": ("X_HW_FlowCtrlEnable", "xsd:boolean", "bool"),
}

VOICE_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "directory_number": ("DirectoryNumber", "xsd:string", "string"),
    "sip_username": ("SIP.AuthUserName", "xsd:string", "string"),
    "sip_password": ("SIP.AuthPassword", "xsd:string", "string"),
}

GENERAL_FIELDS = {
    "provisioning_code": ("ProvisioningCode", "xsd:string", "string"),
    "led_switch": ("X_HW_LedSwitch", "xsd:boolean", "bool"),
}

PORT_MAPPING_FIELDS = {
    "enabled": ("PortMappingEnabled", "xsd:boolean", "bool"),
    "description": ("PortMappingDescription", "xsd:string", "string"),
    "external_port": ("ExternalPort", "xsd:unsignedInt", "int"),
    "internal_port": ("InternalPort", "xsd:unsignedInt", "int"),
    "internal_client": ("InternalClient", "xsd:string", "string"),
    "protocol": ("PortMappingProtocol", "xsd:string", "string"),
    "remote_host": ("RemoteHost", "xsd:string", "string"),
}

IP_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "conn_name": ("Name", "xsd:string", "string"),
    "connection_type": ("ConnectionType", "xsd:string", "string"),
    "addressing_type": ("AddressingType", "xsd:string", "string"),
    "external_ip": ("ExternalIPAddress", "xsd:string", "string"),
    "subnet_mask": ("SubnetMask", "xsd:string", "string"),
    "gateway": ("DefaultGateway", "xsd:string", "string"),
    "dns": ("DNSServers", "xsd:string", "string"),
    "nat": ("NATEnabled", "xsd:boolean", "bool"),
    "vlan": ("X_HW_VLAN", "xsd:unsignedInt", "int"),
}


async def _send_per_field(client: GenieAcsClient, device_id: str,
                          base: str, field_map: dict, fields: dict) -> dict:
    """Kirim tiap field sebagai task terpisah; kumpulkan yang terkirim/gagal.

    Field yang task-nya hanya terantre di ACS (HTTP 202) masuk
    daftar queued, bukan sent: perangkat belum menerimanya.
    """
    if not isinstance(fields, dict):
        raise AcsError("fields harus objek")
    sent: list[str] = []
    queued: list[str] = []
    failed: list[str] = []
    failed_transient: list[str] = []
    for key, (suffix, typ, cast) in field_map.items():
        if key not in fields or fields[key] in (None, ""):
            continue
        try:
            value = _cast(fields[key], cast)
            if cast == "int":
                value = _validate_xsd_int(value, typ)
        except (TypeError, ValueError):
            failed.append(key)
            continue
        try:
            if await client.set_params(device_id, {f"{base}.{suffix}": (value, typ)}):
                queued.append(key)
            else:
                sent.append(key)
        except AcsError as exc:
            # Sebab sesaat (transport/timeout/5xx) dipisah dari
            # penolakan deterministik: pemanggil me-retry yang
            # sesaat, bukan menutup job permanen (C-P3).
            if getattr(exc, "transient", False):
                failed_transient.append(key)
            else:
                failed.append(key)
    return {"sent": sent, "queued": queued, "failed": failed,
            "failed_transient": failed_transient}


_WAN_PPP_BASE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+"
    r"\.WANPPPConnection\.\d+$")
_WAN_IP_BASE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+"
    r"\.WANIPConnection\.\d+$")


def _validated_vlan_field(fields: dict) -> tuple[dict, bool]:
    """Salinan fields dengan VLAN WAN tervalidasi ketat, plus penanda
    VLAN tidak sah. Pertahanan worker sesudah validator enqueue:
    int(True)=1 dan int(6.9)=6 tidak boleh lolos lewat parameter
    native, dan VLAN di atas 4094 tidak pernah sah di perangkat.
    Field lain tetap dikirim per-field; hanya vlan yang gagal."""
    if not isinstance(fields, dict):
        raise AcsError("fields harus objek")
    cleaned = dict(fields)
    if cleaned.get("vlan") in (None, ""):
        return cleaned, False
    try:
        vlan = _validate_xsd_int(_cast(cleaned["vlan"], "int"),
                                 "xsd:unsignedInt")
        if not 1 <= vlan <= 4094:
            raise ValueError("VLAN di luar 1-4094")
    except (TypeError, ValueError):
        cleaned.pop("vlan", None)
        return cleaned, True
    cleaned["vlan"] = vlan
    return cleaned, False


async def edit_ppp_params(client: GenieAcsClient, device_id: str,
                          fields: dict, base: str | None = None) -> dict:
    base = base or ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
                    ".WANPPPConnection.1")
    if not isinstance(base, str) or not _WAN_PPP_BASE.match(base):
        # Pertahanan kedua sesudah validator enqueue (pola voice):
        # base bebas menulis suffix PPP ke subtree lain, mis.
        # ManagementServer.Enable.
        raise AcsError(f"base_path PPP tidak valid: {base}")
    fields, vlan_invalid = _validated_vlan_field(fields)
    result = await _send_per_field(client, device_id, base, PPP_FIELDS, fields)
    if vlan_invalid:
        result["failed"].append("vlan")
        return result
    # VLAN juga ke parameter standar: device non-Huawei (FiberHome) tidak
    # membaca X_HW_VLAN, hanya VLANID/VLANEnable native. Dua parameter
    # itu alternatif untuk device yang berbeda, bukan pasangan yang
    # sama-sama wajib: vlan gagal hanya bila keduanya gagal.
    if fields.get("vlan") not in (None, ""):
        try:
            vlan = fields["vlan"]
            queued = await client.set_params(
                device_id, {f"{base}.VLANID": (vlan, "xsd:unsignedInt")})
            queued = await client.set_params(
                device_id, {f"{base}.VLANEnable": (True, "xsd:boolean")}) or queued
            if "vlan" in result["failed"]:
                result["failed"].remove("vlan")
            if "vlan" in result["failed_transient"]:
                result["failed_transient"].remove("vlan")
            if queued:
                if "vlan" in result["sent"]:
                    result["sent"].remove("vlan")
                if "vlan" not in result["queued"]:
                    result["queued"].append("vlan")
            elif "vlan" not in result["sent"]:
                result["sent"].append("vlan")
        except (AcsError, TypeError, ValueError) as exc:
            if "vlan" not in result["sent"] \
                    and "vlan" not in result["failed"] \
                    and "vlan" not in result["failed_transient"]:
                if getattr(exc, "transient", False):
                    result["failed_transient"].append("vlan")
                else:
                    result["failed"].append("vlan")
    return result


async def edit_wlan_params(client: GenieAcsClient, device_id: str,
                           fields: dict, wlan_index: int = 1) -> dict:
    base = f"InternetGatewayDevice.LANDevice.1.WLANConfiguration.{wlan_index}"
    return await _send_per_field(client, device_id, base, WLAN_FIELDS, fields)


async def edit_ip_params(client: GenieAcsClient, device_id: str,
                         fields: dict, base: str) -> dict:
    if not isinstance(base, str) or not base or not _WAN_IP_BASE.match(base):
        raise AcsError(f"base_path IP tidak valid: {base}")
    fields, vlan_invalid = _validated_vlan_field(fields)
    result = await _send_per_field(client, device_id, base, IP_FIELDS, fields)
    if vlan_invalid:
        result["failed"].append("vlan")
    return result


async def edit_section_params(client: GenieAcsClient, device_id: str,
                              section: str, fields: dict,
                              index: int = 1, base: str | None = None) -> dict:
    """Ubah field satu kartu panel TR-069 (security/lan_dhcp/dll)."""
    maps = {
        "security": ("InternetGatewayDevice", SECURITY_FIELDS),
        "lan_dhcp": ("InternetGatewayDevice.LANDevice.1.LANHostConfigManagement",
                     LAN_DHCP_FIELDS),
        "lan_port": (f"InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig.{index}",
                     LAN_PORT_FIELDS),
        "voice": (base or ("InternetGatewayDevice.Services.VoiceService.1"
                           f".VoiceProfile.1.Line.{index}"), VOICE_FIELDS),
        "general": ("InternetGatewayDevice.DeviceInfo", GENERAL_FIELDS),
    }
    if section not in maps:
        raise AcsError(f"Section tidak dikenal: {section}")
    if section == "voice" and base and (not isinstance(base, str)
            or not re.match(
            r"^InternetGatewayDevice\.Services\.VoiceService\.\d+"
            r"\.VoiceProfile\.\d+\.Line\.\d+$", base)):
        # Pertahanan kedua sesudah validator enqueue: base voice
        # bebas menulis suffix voice ke subtree lain (mis.
        # ManagementServer.Enable).
        raise AcsError(f"base_path voice tidak valid: {base}")
    section_base, field_map = maps[section]
    return await _send_per_field(client, device_id, section_base, field_map, fields)


async def add_port_mapping(client: GenieAcsClient, device_id: str,
                           wan_base: str, fields: dict) -> dict:
    """Tambah PortMapping: addObject lalu isi field instance baru."""
    if not isinstance(wan_base, str) or not (
            _WAN_PPP_BASE.match(wan_base) or _WAN_IP_BASE.match(wan_base)):
        raise AcsError(f"base_path WAN tidak valid: {wan_base}")
    before = await client.get_device(device_id)
    if before is None:
        raise AcsError("Device tidak ditemukan di ACS")
    wan = find_wan_instances(before)
    node = next((e["node"] for e in wan["ppp"] + wan["ip"]
                 if e["path"] == wan_base), None)
    if node is None:
        raise AcsError("Koneksi WAN tidak ditemukan di pohon device")
    # Retry job sesudah addObject sukses tetapi pengisian field gagal
    # meninggalkan instance kosong atau terisi sebagian: pakai ulang
    # instance itu, jangan membuat PortMapping kedua (idempotensi
    # terhadap retry). Instance cocok bila ExternalPort-nya sama
    # dengan yang diminta, atau pasangan InternalClient/InternalPort
    # sama; instance kosong (ExternalPort belum terisi) juga cocok
    # karena itulah sisa addObject yang pengisiannya gagal (F7).
    # Protokol ikut menentukan kecocokan: ExternalPort yang sama
    # untuk TCP dan UDP adalah dua mapping sah yang berbeda, jadi
    # permintaan UDP tidak boleh memakai ulang instance TCP lalu
    # menimpa protokolnya sampai mapping TCP lama hilang.
    def _same_port(actual, wanted) -> bool:
        try:
            return wanted is not None and int(actual) == int(wanted)
        except (TypeError, ValueError):
            return False

    def _protocol_compatible(pm_node) -> bool:
        wanted = str(fields.get("protocol") or "").strip().lower()
        actual = str(_val(pm_node, "PortMappingProtocol") or "").strip().lower()
        return not wanted or not actual or wanted == actual

    for idx, pm_node in _instances(node.get("PortMapping")):
        ext = _val(pm_node, "ExternalPort")
        if _protocol_compatible(pm_node) and (
                ext in (None, 0, "", "0")
                or _same_port(ext, fields.get("external_port"))
                or (str(_val(pm_node, "InternalClient") or "")
                    == str(fields.get("internal_client") or "")
                    and fields.get("internal_client")
                    and _same_port(_val(pm_node, "InternalPort"),
                                   fields.get("internal_port")))):
            return await _send_per_field(
                client, device_id, f"{wan_base}.PortMapping.{idx}",
                PORT_MAPPING_FIELDS, fields)
    before_idx = {i for i, _n in _instances(node.get("PortMapping"))}
    # addObject terantre (202) atau task yang sama masih pending
    # BUKAN selesai: task itu hanya membuat instance kosong saat
    # inform berikutnya, field mapping tidak pernah terkirim.
    # Jawab gagal sesaat supaya job di-retry; retry menemukan
    # instance kosong itu lewat jalur pakai-ulang di atas dan
    # mengisinya (putaran 74). Penjaga pending mencegah retry
    # mengantrekan addObject kedua selagi yang pertama belum jalan.
    add_state = await add_object_guarded(
        client, device_id, f"{wan_base}.PortMapping")
    if add_state != "sent":
        return {"sent": [], "queued": [], "failed": [],
                "failed_transient": ["port_mapping"]}
    after = await client.get_device(device_id)
    wan_after = find_wan_instances(after or {})
    node_after = next((e["node"] for e in wan_after["ppp"] + wan_after["ip"]
                       if e["path"] == wan_base), None)
    new_idx = [i for i, _n in _instances((node_after or {}).get("PortMapping"))
               if i not in before_idx]
    if not new_idx:
        raise AcsError("Instance PortMapping baru tidak terbaca sesudah addObject")
    base = f"{wan_base}.PortMapping.{new_idx[0]}"
    return await _send_per_field(client, device_id, base, PORT_MAPPING_FIELDS, fields)


_PORT_MAPPING_PATH_RE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+"
    r"\.(?:WANPPPConnection|WANIPConnection)\.\d+\.PortMapping\.\d+$")


async def delete_port_mapping(client: GenieAcsClient, device_id: str,
                              path: str) -> dict:
    # Path harus instance PortMapping WAN yang persis: cek substring
    # ".PortMapping." saja meloloskan path karangan seperti
    # ManagementServer.PortMapping.1 ke deleteObject (F7).
    if not isinstance(path, str) or not _PORT_MAPPING_PATH_RE.match(path):
        raise AcsError("Path bukan instance PortMapping")
    queued = await client.delete_object(device_id, path)
    return {"sent": [] if queued else ["port_mapping"],
            "queued": ["port_mapping"] if queued else [], "failed": [],
            "failed_transient": []}


# ACL FiberHome (X_FH_ACL, terverifikasi live HG6045F3 2026-12-05):
# Enable saklar utama (string "1"/"0"), Rule.{i} berisi Enable
# (unsignedInt), StartIp/EndIp (kosong = semua IP), Protocol,
# Interface, Direction (1 = akses masuk), WanPort (0 = semua port).
# Rule ALL/WAN kosong terbukti membuka web ONU dari IP WAN (HTTP 200).
FH_ACL_BASE = "InternetGatewayDevice.X_FH_ACL"
FH_ACL_RULE_FIELDS = {
    "enable": ("Enable", "xsd:unsignedInt", "bool"),
    "start_ip": ("StartIp", "xsd:string", "string"),
    "end_ip": ("EndIp", "xsd:string", "string"),
    "protocol": ("Protocol", "xsd:string", "string"),
    "interface": ("Interface", "xsd:string", "string"),
}
FH_ACL_PROTOCOLS = ("ALL", "TCP", "UDP", "ICMP")
FH_ACL_INTERFACES = ("WAN", "LAN")


async def _send_fh_rule(client: GenieAcsClient, device_id: str,
                        index, rule_fields: dict, *,
                        include_defaults: bool) -> dict:
    """Kirim semua field aturan dalam SATU task setParameterValues.

    Per-field terpisah membuat task pertama terantre (202) selagi
    sesi CWMP belum terbentuk sementara task berikutnya terkirim,
    sehingga aturan terpasang sebagian (kasus live 2026-12-05:
    Enable terantre, field lain terkirim). Satu task atomik: semua
    terkirim atau semua terantre. IP kosong tetap terkirim karena
    kosong berarti semua IP.
    """
    params: dict[str, tuple] = {}
    sent: list[str] = []
    for key, (suffix, typ, cast) in FH_ACL_RULE_FIELDS.items():
        if key not in rule_fields:
            continue
        value = rule_fields[key]
        if cast == "bool":
            parsed = _fh_bool(value)
            if parsed is None:
                # Nilai tak dikenal tidak boleh diam-diam menjadi 0:
                # aturan aktif berubah nonaktif tanpa bukti.
                raise AcsError(
                    f"nilai boolean tidak dikenal untuk field {key}")
            value = 1 if parsed else 0
        params[f"{FH_ACL_BASE}.Rule.{index}.{suffix}"] = (value, typ)
        sent.append(key)
    if include_defaults:
        params[f"{FH_ACL_BASE}.Rule.{index}.Direction"] = (1, "xsd:unsignedInt")
        params[f"{FH_ACL_BASE}.Rule.{index}.WanPort"] = (0, "xsd:unsignedInt")
    if not params:
        return {"sent": [], "queued": [], "failed": [], "failed_transient": []}
    try:
        queued = await client.set_params(device_id, params, timeout=45.0)
    except AcsError as exc:
        if getattr(exc, "transient", False):
            return {"sent": [], "queued": [], "failed": [],
                    "failed_transient": sent}
        return {"sent": [], "queued": [], "failed": sent,
                "failed_transient": []}
    return {"sent": [] if queued else sent,
            "queued": sent if queued else [],
            "failed": [], "failed_transient": []}


def _fh_rule_empty(node) -> bool:
    return not _val(node, "Protocol") and not _val(node, "StartIp") \
        and not _val(node, "EndIp")


def _fh_snapshot_from_device(acl) -> list[tuple[str, dict]]:
    """Snapshot aturan ACL yang benar-benar ada di perangkat.

    Instance kosong bukan aturan dan tidak masuk snapshot. Enable
    aturan yang tidak terbaca menghentikan tambah SEBELUM
    addObject meresetnya: aturan yang tidak bisa dipulihkan persis
    tidak boleh dihancurkan lebih dulu."""
    snapshot = []
    for idx, node in _instances(acl.get("Rule")):
        if _fh_rule_empty(node):
            continue
        enable = _fh_bool(_val(node, "Enable"))
        if enable is None:
            raise AcsError(
                f"Nilai Enable aturan ACL {idx} tidak terbaca; "
                "tambah aturan dibatalkan supaya aturan lama tidak hilang")
        snapshot.append((idx, {
            "enable": enable,
            "start_ip": _val(node, "StartIp") or "",
            "end_ip": _val(node, "EndIp") or "",
            "protocol": _val(node, "Protocol") or "ALL",
            "interface": _val(node, "Interface") or "WAN",
        }))
    return snapshot


async def _fh_restore_snapshot(client: GenieAcsClient, device_id: str,
                               snapshot: list[tuple[str, dict]]) -> dict:
    """Pasang ulang semua aturan snapshot; kegagalan satu aturan
    tidak menghentikan pemulihan aturan lain. Hasil kosong berarti
    seluruh snapshot pulih."""
    failed: list[str] = []
    failed_transient: list[str] = []
    for idx, old_fields in snapshot:
        res = await _send_fh_rule(
            client, device_id, idx, old_fields, include_defaults=True)
        failed.extend(res["failed"])
        failed_transient.extend(res["failed_transient"])
    return {"sent": [], "queued": [], "failed": failed,
            "failed_transient": failed_transient}


async def edit_fh_acl(client: GenieAcsClient, device_id: str,
                      fields: dict, *, saved_snapshot=None,
                      snapshot_store=None) -> dict:
    """Saklar utama + CRUD aturan ACL FiberHome.

    action: set_master (acl_enable), add, update (index), delete
    (index). Tambah aturan memakai ulang instance kosong sisa
    addObject yang pengisiannya gagal (idempoten terhadap retry,
    pola add_port_mapping).

    saved_snapshot/snapshot_store: snapshot aturan lama yang
    dipersist pemanggil (payload job) SEBELUM addObject pertama.
    Firmware mereset aturan lama saat addObject; bila pemulihan
    gagal sesaat, retry membaca perangkat yang aturannya sudah
    kosong dan snapshot dari perangkat tidak lagi memuat isi
    aslinya — tanpa snapshot tersimpan, retry mengisi instance
    kosong dengan aturan baru dan aturan lama hilang diam-diam
    (temuan putaran 56).
    """
    action = str(fields.get("action") or "set_master")
    if action == "set_master":
        # ACL.Enable dan RemoteAccess adalah gerbang berlapis akses
        # web WAN: dikirim bersama dalam satu task supaya tidak ada
        # keadaan setengah (ACL izin tapi web-server WAN mati).
        params: dict[str, tuple] = {}
        sent: list[str] = []
        if isinstance(fields.get("acl_enable"), bool):
            params[f"{FH_ACL_BASE}.Enable"] = (
                "1" if fields["acl_enable"] else "0", "xsd:string")
            sent.append("acl_enable")
        if isinstance(fields.get("remote_access"), bool):
            params["InternetGatewayDevice.UserInterface"
                   ".X_FH_WebUserInfo.RemoteAccess"] = (
                "1" if fields["remote_access"] else "0", "xsd:string")
            sent.append("remote_access")
        if not params:
            raise AcsError("acl_enable atau remote_access harus boolean")
        try:
            queued = await client.set_params(device_id, params, timeout=45.0)
        except AcsError as exc:
            if getattr(exc, "transient", False):
                return {"sent": [], "queued": [], "failed": [],
                        "failed_transient": sent}
            return {"sent": [], "queued": [], "failed": sent,
                    "failed_transient": []}
        return {"sent": [] if queued else sent,
                "queued": sent if queued else [],
                "failed": [], "failed_transient": []}
    if action == "delete":
        index = fields.get("index")
        if type(index) is not int or not 1 <= index <= 64:
            raise AcsError("index aturan tidak valid")
        queued = await client.delete_object(
            device_id, f"{FH_ACL_BASE}.Rule.{index}")
        return {"sent": [] if queued else ["acl_rule"],
                "queued": ["acl_rule"] if queued else [],
                "failed": [], "failed_transient": []}
    if action not in ("add", "update"):
        raise AcsError(f"action ACL tidak dikenal: {action}")
    rule_fields = {k: fields[k] for k in FH_ACL_RULE_FIELDS if k in fields}
    for key in ("protocol", "interface"):
        if isinstance(rule_fields.get(key), str):
            rule_fields[key] = rule_fields[key].upper()
    if action == "update":
        index = fields.get("index")
        if type(index) is not int or not 1 <= index <= 64:
            raise AcsError("index aturan tidak valid")
        return await _send_fh_rule(
            client, device_id, index, rule_fields, include_defaults=False)
    # add: firmware HG6045F3 me-RESET semua rule lama jadi kosong
    # saat addObject (bug terkonfirmasi SmartOLT live), jadi snapshot
    # aturan lama dipasang ulang sesudah addObject sebelum aturan
    # baru diisi.
    before = await client.get_device(device_id)
    if before is None:
        raise AcsError("Device tidak ditemukan di ACS")
    acl = (before.get("InternetGatewayDevice") or {}).get("X_FH_ACL") or {}
    instances = _instances(acl.get("Rule"))
    empties = [idx for idx, node in instances if _fh_rule_empty(node)]
    if saved_snapshot is not None:
        snapshot = [(str(idx), dict(old)) for idx, old in saved_snapshot]
    else:
        snapshot = _fh_snapshot_from_device(acl)
    snapshot_idx = {idx for idx, _old in snapshot}
    extra_empties = [idx for idx in empties if idx not in snapshot_idx]
    if saved_snapshot is not None:
        # Retry sesudah addObject pernah jalan: pulihkan snapshot
        # tersimpan dulu (aturan ter-reset kembali utuh), baru isi
        # instance kosong di luar snapshot. Pemulihan belum tuntas
        # berarti aturan baru belum boleh diisi.
        res = await _fh_restore_snapshot(client, device_id, snapshot)
        if res["failed"] or res["failed_transient"]:
            return res
        if extra_empties:
            return await _send_fh_rule(
                client, device_id, extra_empties[0], rule_fields,
                include_defaults=True)
        # Instance baru belum ada (addObject sebelumnya masih
        # terantre): lanjut ke addObject di bawah, snapshot yang
        # sama dipasang ulang sesudahnya.
    elif len(extra_empties) == 1:
        # Satu instance kosong sisa addObject yang pemulihannya
        # tuntas: pakai ulang (idempoten terhadap retry).
        return await _send_fh_rule(
            client, device_id, extra_empties[0], rule_fields,
            include_defaults=True)
    elif len(extra_empties) > 1 and snapshot:
        # Banyak instance kosong di samping aturan utuh tanpa
        # snapshot tersimpan: pemulihan percobaan lama (sebelum
        # snapshot dipersist) mungkin belum tuntas dan isi aturan
        # ter-reset sudah tidak ada di perangkat. Mengisi satu
        # kosong lalu menjawab sukses akan menyembunyikan kehilangan
        # itu; gagal jujur supaya operator memeriksa tabel ACL.
        raise AcsError(
            "Ditemukan beberapa instance aturan ACL kosong; aturan "
            "lama mungkin ter-reset percobaan sebelumnya, periksa "
            "tabel ACL sebelum menambah aturan")
    # Persist snapshot SEBELUM addObject mereset aturan lama.
    if snapshot_store is not None and saved_snapshot is None and snapshot:
        await snapshot_store(snapshot)
    before_idx = {i for i, _n in instances}
    # addObject terantre (202) atau task yang sama masih pending
    # BUKAN selesai: task itu mereset aturan lama dan membuat
    # instance kosong saat inform berikutnya, sedangkan pemulihan
    # snapshot dan pengisian aturan baru tidak pernah jalan.
    # Jawab gagal sesaat supaya job di-retry; retry memulihkan
    # snapshot tersimpan lalu mengisi instance kosongnya
    # (putaran 74). Penjaga pending mencegah addObject kedua
    # selagi yang pertama belum tereksekusi.
    add_state = await add_object_guarded(
        client, device_id, f"{FH_ACL_BASE}.Rule")
    if add_state != "sent":
        return {"sent": [], "queued": [], "failed": [],
                "failed_transient": ["acl_rule"]}
    after = await client.get_device(device_id)
    acl_after = ((after or {}).get("InternetGatewayDevice") or {}) \
        .get("X_FH_ACL") or {}
    new_idx = [i for i, _n in _instances(acl_after.get("Rule"))
               if i not in before_idx]
    if not new_idx:
        raise AcsError("Instance aturan ACL baru tidak ditemukan sesudah addObject")
    # Pasang ulang aturan lama yang ter-reset addObject; aturan
    # baru hanya diisi sesudah pemulihan tuntas.
    res = await _fh_restore_snapshot(client, device_id, snapshot)
    if res["failed"] or res["failed_transient"]:
        return res
    return await _send_fh_rule(
        client, device_id, new_idx[0], rule_fields, include_defaults=True)


async def edit_generic_params(client: GenieAcsClient, device_id: str,
                              items: list[dict]) -> dict:
    """Satu task untuk semua field generik (path divalidasi whitelist)."""
    if not isinstance(items, list):
        raise AcsError("items generik harus daftar")
    param_values: dict = {}
    failed: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            failed.append("(item tidak valid)")
            continue
        path = str(item.get("path") or "")
        try:
            _require_igd_path(path)
            if path.startswith("InternetGatewayDevice.ManagementServer"):
                # Pertahanan kedua sesudah validator enqueue: jalur
                # generik tidak pernah menyentuh ManagementServer
                # (kendali ACS atas ONU).
                raise AcsError(f"Path generik dilarang: {path}")
        except AcsError:
            failed.append(path or "(path kosong)")
            continue
        typ = str(item.get("type") or "xsd:string")
        raw = item.get("value", "")
        try:
            if typ in ("xsd:unsignedInt", "xsd:int"):
                # int() polos menerima bool (True -> 1) dan memotong
                # float pecahan (1.5 -> 1) diam-diam, dan tidak
                # memeriksa rentang unsignedInt: pakai _cast ketat
                # yang sama dengan jalur per-field (F7).
                value = _validate_xsd_int(_cast(raw, "int"), typ)
            elif typ == "xsd:boolean":
                value = _cast(raw, "bool")
            else:
                value = raw
        except (TypeError, ValueError):
            failed.append(path)
            continue
        param_values[path] = (value, typ)
    if failed:
        raise AcsError("Path tidak valid: " + ", ".join(failed))
    if not param_values:
        raise AcsError("Tidak ada field untuk diubah.")
    queued = await client.set_params(device_id, param_values, timeout=25.0)
    if queued:
        return {"sent": [], "queued": sorted(param_values), "failed": [],
                "failed_transient": []}
    return {"sent": sorted(param_values), "queued": [], "failed": [],
            "failed_transient": []}


def find_wan_instances(device: dict) -> dict:
    """Semua instance WAN PPP/IP di pohon device (indeks apa pun)."""
    igd = device.get("InternetGatewayDevice") or {}
    ppp_list, ip_list = [], []
    for wd_key, wd in _instances(igd.get("WANDevice")):
        for wcd_key, wcd in _instances(wd.get("WANConnectionDevice")):
            for idx, conn in _instances(wcd.get("WANPPPConnection")):
                ppp_list.append({
                    "index": int(wcd_key) if str(wcd_key).isdigit() else wcd_key,
                    "path": (f"InternetGatewayDevice.WANDevice.{wd_key}"
                             f".WANConnectionDevice.{wcd_key}.WANPPPConnection.{idx}"),
                    "node": conn,
                })
            for idx, conn in _instances(wcd.get("WANIPConnection")):
                ip_list.append({
                    "index": int(wcd_key) if str(wcd_key).isdigit() else wcd_key,
                    "path": (f"InternetGatewayDevice.WANDevice.{wd_key}"
                             f".WANConnectionDevice.{wcd_key}.WANIPConnection.{idx}"),
                    "node": conn,
                })
    return {"ppp": ppp_list, "ip": ip_list}


def _val(node, key):
    item = (node or {}).get(key)
    return item.get("_value") if isinstance(item, dict) else None


def _sub(node, *keys):
    for key in keys:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _wlan_password(node: dict):
    def _v(parent, key):
        child = parent.get(key) if isinstance(parent, dict) else None
        return child.get("_value") if isinstance(child, dict) else None
    psk = ((node.get("PreSharedKey") or {}).get("1") or {})
    value = _v(psk, "KeyPassphrase") or _v(node, "KeyPassphrase")
    if not isinstance(value, str) or not value:
        return None
    if len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value):
        return None
    return value


def _port_mappings(node, base_path: str) -> list[dict]:
    out = []
    for idx, pm in _instances(node.get("PortMapping")):
        out.append({
            "index": int(idx) if idx.isdigit() else idx,
            "path": f"{base_path}.PortMapping.{idx}",
            "enabled": _val(pm, "PortMappingEnabled"),
            "description": _val(pm, "PortMappingDescription"),
            "external_port": _val(pm, "ExternalPort"),
            "external_port_end": _val(pm, "ExternalPortEndRange"),
            "internal_port": _val(pm, "InternalPort"),
            "internal_client": _val(pm, "InternalClient"),
            "protocol": _val(pm, "PortMappingProtocol"),
            "remote_host": _val(pm, "RemoteHost"),
            "lease_duration": _val(pm, "PortMappingLeaseDuration"),
        })
    return out


def _fh_acl_summary(igd: dict, info: dict) -> dict | None:
    """ACL FiberHome (X_FH_ACL) untuk kartu Security varian FiberHome.

    None bila device bukan FiberHome. Device FiberHome yang subtree
    ACL-nya belum pernah di-refresh menjawab enable None + rules
    kosong supaya kartu tetap tampil dan tombol refresh memuatnya,
    bukan menyamar sebagai kartu Security Huawei yang serba kosong.
    """
    acl = igd.get("X_FH_ACL")
    manufacturer = str(_val(info, "Manufacturer") or "")
    model = str(_val(info, "ModelName") or "")
    is_fh = isinstance(acl, dict) or "fiberhome" in manufacturer.lower() \
        or model.upper().startswith("HG6")
    if not is_fh:
        return None
    if not isinstance(acl, dict):
        return {"enable": None, "mode": None, "remote_access": None,
                "rules": []}
    rules = []
    for idx, node in _instances(acl.get("Rule")):
        rules.append({
            "index": int(idx) if idx.isdigit() else idx,
            "enable": _fh_bool(_val(node, "Enable")),
            "start_ip": _val(node, "StartIp") or "",
            "end_ip": _val(node, "EndIp") or "",
            "protocol": _val(node, "Protocol") or "ALL",
            "interface": _val(node, "Interface") or "WAN",
            "direction": _val(node, "Direction"),
            "wan_port": _val(node, "WanPort"),
        })
    rules.sort(key=lambda r: r["index"] if isinstance(r["index"], int) else 0)
    return {
        "enable": _fh_bool(_val(acl, "Enable")),
        "mode": _val(acl, "AclMode"),
        # Gerbang ketiga akses web WAN FiberHome: switch web-server
        # sisi WAN, terpisah dari ACL (terbukti SmartOLT live:
        # ACL benar tapi RemoteAccess=0 membuat port 80/443 tertutup).
        "remote_access": _fh_bool(_val(
            _sub(igd, "UserInterface", "X_FH_WebUserInfo"), "RemoteAccess")),
        "rules": rules,
    }


def _fh_bool(value) -> bool | None:
    """Bool TR-069 yang terbaca pasti; bentuk lain None (tidak
    terbaca), tidak pernah ditebak."""
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true"):
            return True
        if lowered in ("0", "false"):
            return False
        return None
    if value in (1, True):
        return True
    if value in (0, False):
        return False
    return None


def device_identity(device: dict) -> tuple:
    """(device_id, serial_number) device ACS tanpa ringkasan penuh.

    Satu definisi ekstraksi identitas yang sama dengan
    device_summary: penyaringan scope dan pencocokan daftar device
    hanya butuh dua nilai ini, sedangkan device_summary membangun
    seluruh kartu (PPP, LAN, hosts, security, voice) per device.
    Membangun ringkasan penuh untuk device tenant lain yang akan
    dibuang penyaring scope adalah kerja sia-sia di jalur status
    dan faults (putaran 57).
    """
    # Serial dibaca dari kedua akar model data: device TR-181
    # (Device.) tidak punya InternetGatewayDevice, dan membaca
    # akar IGD saja membuat device itu tidak pernah cocok ke ONU
    # mana pun (tidak terlihat pengguna ter-scope, tanpa atribusi
    # untuk Superadmin) padahal pencarian device per serial di
    # jalur lain sudah memeriksa kedua akar.
    serial = tree_get(device, "InternetGatewayDevice.DeviceInfo.SerialNumber")
    if not serial:
        serial = tree_get(device, "Device.DeviceInfo.SerialNumber")
    return device.get("_id"), serial


def device_summary(device: dict) -> dict:
    """Ringkasan device ACS untuk API (tanpa password WiFi/PPPoE).

    Bentuk mengikuti kartu-kartu halaman device SmartOLT: General,
    PPP/IP Interface, Port Forward, LAN DHCP, LAN Ports + Counters,
    Wireless LAN + Counters, Hosts, Security, Voice, Device Log.
    Nilai yang belum pernah di-refresh di ACS tampil None (jujur),
    frontend menawarkan refresh per kartu.
    """
    igd = device.get("InternetGatewayDevice") or {}
    info = igd.get("DeviceInfo") or {}

    def val(node, key):
        return _val(node, key)

    wan = find_wan_instances(device)
    ppp_out = []
    for entry in wan["ppp"]:
        node = entry["node"]
        ppp_out.append({
            "index": entry["index"],
            "path": entry["path"],
            "name": val(node, "Name"),
            "enable": val(node, "Enable"),
            "username": val(node, "Username"),
            # Kata sandi PPPoE terbaca di Huawei; pemilik mengizinkan
            # tampil di panel TR-069 (2026-12-04). Endpoint manajer.
            "password": val(node, "Password") or None,
            "connection_status": val(node, "ConnectionStatus"),
            "connection_type": val(node, "ConnectionType"),
            "external_ip": val(node, "ExternalIPAddress"),
            "mac": val(node, "MACAddress"),
            "vlan": val(node, "X_HW_VLAN") or val(node, "VLANID"),
            "nat": val(node, "NATEnabled"),
            "service_list": val(node, "X_HW_SERVICELIST"),
            "uptime": val(node, "Uptime"),
            "service_name": val(node, "PPPoEServiceName"),
            "trigger": val(node, "ConnectionTrigger"),
            "mru": val(node, "CurrentMRUSize") or val(node, "MaxMRUSize"),
            "max_mru": val(node, "MaxMRUSize"),
            "port_mappings": _port_mappings(node, entry["path"]),
        })
    ip_out = []
    for entry in wan["ip"]:
        node = entry["node"]
        ip_out.append({
            "index": entry["index"],
            "path": entry["path"],
            "name": val(node, "Name"),
            "enable": val(node, "Enable"),
            "connection_type": val(node, "ConnectionType"),
            "addressing_type": val(node, "AddressingType"),
            "external_ip": val(node, "ExternalIPAddress"),
            "subnet_mask": val(node, "SubnetMask"),
            "gateway": val(node, "DefaultGateway"),
            "dns": val(node, "DNSServers"),
            "mac": val(node, "MACAddress"),
            "connection_status": val(node, "ConnectionStatus"),
            "vlan": val(node, "X_HW_VLAN") or val(node, "VLANID"),
            "nat": val(node, "NATEnabled"),
            "service_list": val(node, "X_HW_SERVICELIST"),
            "port_mappings": _port_mappings(node, entry["path"]),
        })

    lan = igd.get("LANDevice", {}).get("1", {}) if isinstance(igd.get("LANDevice"), dict) else {}
    wlan_out = []
    for idx, node in _instances(lan.get("WLANConfiguration")):
        associated = []
        for _ai, an in _instances(node.get("AssociatedDevice")):
            associated.append({
                "mac": val(an, "AssociatedDeviceMACAddress"),
                "ip": val(an, "AssociatedDeviceIPAddress"),
                "signal": val(an, "X_HW_RSSI") or val(an, "SignalStrength"),
                "authenticated": val(an, "AssociatedDeviceAuthenticationState"),
            })
        wlan_out.append({
            "index": int(idx) if idx.isdigit() else idx,
            "ssid": val(node, "SSID"),
            "bssid": val(node, "BSSID"),
            "status": val(node, "Status"),
            "enable": val(node, "Enable"),
            "radio_enabled": val(node, "RadioEnabled"),
            "channel": val(node, "Channel"),
            "auto_channel": val(node, "AutoChannelEnable"),
            "standard": val(node, "Standard") or val(node, "X_HW_Standard"),
            "rf_band": val(node, "X_HW_RFBand"),
            "channel_width": val(node, "X_HW_CurrentOperatingChannelBandwidth"),
            "ssid_broadcast": val(node, "SSIDAdvertisementEnabled"),
            "beacon_type": val(node, "BeaconType"),
            "wpa_encryption": val(node, "IEEE11iEncryptionModes") or val(node, "WPAEncryptionModes"),
            "regulatory_domain": val(node, "RegulatoryDomain"),
            "tx_power": val(node, "TransmitPower"),
            "tx_power_supported": val(node, "TransmitPowerSupported"),
            "max_devices": val(node, "X_HW_AssociateNum"),
            "wmm": val(node, "WMMEnable"),
            "mac_filter": val(node, "MACAddressControlEnabled"),
            # Kata sandi WiFi terbaca di Huawei (keputusan pemilik
            # 2026-12-04: boleh ditampilkan di panel). Nilai 64 hex
            # adalah PSK turunan, bukan kata sandi: jangan tampilkan.
            "password": _wlan_password(node),
            "total_associations": val(node, "TotalAssociations"),
            "associated": associated,
            "counters": {
                "bytes_sent": val(node, "TotalBytesSent"),
                "bytes_received": val(node, "TotalBytesReceived"),
                "packets_sent": val(node, "TotalPacketsSent"),
                "packets_received": val(node, "TotalPacketsReceived"),
                "psk_failures": val(node, "TotalPSKFailures"),
                "integrity_failures": val(node, "TotalIntegrityFailures"),
            },
        })

    host_cfg = lan.get("LANHostConfigManagement") or {}
    ip_iface = {}
    for _idx, node in _instances(host_cfg.get("IPInterface")):
        ip_iface = {"ip": val(node, "IPInterfaceIPAddress"),
                    "subnet": val(node, "IPInterfaceSubnetMask")}
        break

    lan_ports = []
    for idx, node in _instances(lan.get("LANEthernetInterfaceConfig")):
        stats = node.get("Stats") or {}
        lan_ports.append({
            "index": int(idx) if idx.isdigit() else idx,
            "name": val(node, "Name"),
            "enable": val(node, "Enable"),
            "status": val(node, "Status"),
            "mac": val(node, "MACAddress"),
            "speed": val(node, "X_HW_Speed") or val(node, "MaxBitRate"),
            "max_bit_rate": val(node, "MaxBitRate"),
            "duplex": val(node, "X_HW_DuplexMode") or val(node, "DuplexMode"),
            "duplex_mode": val(node, "DuplexMode"),
            "l3_enable": val(node, "X_HW_L3Enable"),
            "flow_control": val(node, "X_HW_FlowCtrlEnable"),
            "counters": {
                "bytes_sent": val(stats, "BytesSent"),
                "bytes_received": val(stats, "BytesReceived"),
                "packets_sent": val(stats, "PacketsSent"),
                "packets_received": val(stats, "PacketsReceived"),
                "errors_sent": val(stats, "ErrorsSent"),
                "errors_received": val(stats, "ErrorsReceived"),
                "discard_sent": val(stats, "DiscardPacketsSent"),
                "discard_received": val(stats, "DiscardPacketsReceived"),
            },
        })

    hosts = []
    for _idx, node in _instances(_sub(lan, "Hosts", "Host")):
        hosts.append({
            "mac": val(node, "MACAddress"),
            "ip": val(node, "IPAddress"),
            "hostname": val(node, "HostName"),
            "interface_type": val(node, "InterfaceType"),
            "active": val(node, "Active"),
            "address_source": val(node, "AddressSource"),
        })

    ui = igd.get("UserInterface") or {}
    web_users = []
    for idx, node in _instances(ui.get("X_HW_WebUserInfo")):
        web_users.append({
            "index": int(idx) if idx.isdigit() else idx,
            "enable": val(node, "Enable"),
            "username": val(node, "UserName"),
        })
    acl = _sub(igd, "X_HW_Security", "AclServices") or {}
    security = {
        "ftp_wan": val(acl, "FTPWanEnable"),
        "ftp_lan": val(acl, "FTPLanEnable"),
        "http_wan": val(acl, "HTTPWanEnable"),
        "http_lan": val(acl, "HTTPLanEnable"),
        "ssh_wan": val(acl, "SSHWanEnable"),
        "ssh_lan": val(acl, "SSHLanEnable"),
        "samba_wan": val(acl, "SamBaWanEnable"),
        "samba_lan": val(acl, "SamBaLanEnable"),
        "telnet_wan": val(acl, "TELNETWanEnable"),
        "telnet_lan": val(acl, "TELNETLanEnable"),
        "icmp_echo": val(_sub(igd, "X_HW_Security", "Dosfilter"),
                         "IcmpEchoReplyEn"),
        "firewall_level": val(_sub(igd, "X_HW_Security"),
                              "X_HW_FirewallLevel"),
        "ssh_enable": val(_sub(ui, "X_HW_CLISSHControl"), "Enable"),
        "telnet_access": val(_sub(ui, "X_HW_CLITelnetAccess"), "Access"),
        "telnet_port": val(_sub(ui, "X_HW_CLITelnetAccess"), "TelnetPort"),
        "telnet_wan_security": val(_sub(ui, "X_HW_CLITelnetAccess"), "X_HW_WanSecurityEnable"),
        "cli_username": val(_sub(ui, "X_HW_CLIUserInfo", "1"), "Username"),
        "web_users": web_users,
        # Filter MAC WiFi dibaca dari WLAN pertama yang terbaca.
        "mac_filter": next(
            (val(n, "MACAddressControlEnabled")
             for _i, n in _instances(lan.get("WLANConfiguration"))), None),
    }

    voice = []
    voice_svc = _sub(igd, "Services", "VoiceService", "1") or {}
    for pidx, profile in _instances(voice_svc.get("VoiceProfile")):
        for lidx, line in _instances(profile.get("Line")):
            voice.append({
                "profile_index": int(pidx) if pidx.isdigit() else pidx,
                "line_index": int(lidx) if lidx.isdigit() else lidx,
                "path": (f"InternetGatewayDevice.Services.VoiceService.1"
                         f".VoiceProfile.{pidx}.Line.{lidx}"),
                "status": val(line, "Status"),
                "enable": val(line, "Enable"),
                "directory_number": val(line, "DirectoryNumber"),
                "sip_username": val(_sub(line, "SIP"), "AuthUserName"),
                "sip_server": val(_sub(profile, "SIP"), "ProxyServer"),
                "sip_port": val(_sub(profile, "SIP"), "ProxyServerPort"),
                "registrar": val(_sub(profile, "SIP"), "RegistrarServer"),
            })

    survey = []
    diag = _sub(lan, "WiFi", "NeighboringWiFiDiagnostic") or {}
    for _idx, node in _instances(diag.get("Result")):
        survey.append({
            "ssid": val(node, "SSID"),
            "bssid": val(node, "BSSID"),
            "channel": val(node, "Channel"),
            "signal": val(node, "SignalStrength"),
            "security": val(node, "SecurityModeEnabled"),
            "standard": val(node, "OperatingStandards"),
        })

    mem_total = val(_sub(info, "MemoryStatus"), "Total")
    mem_free = val(_sub(info, "MemoryStatus"), "Free")
    mgmt = igd.get("ManagementServer") or {}
    _device_id, _serial = device_identity(device)
    return {
        "device_id": _device_id,
        "manufacturer": val(info, "Manufacturer"),
        "model": val(info, "ModelName"),
        "product_class": val(info, "ProductClass"),
        "serial_number": _serial,
        "software_version": val(info, "SoftwareVersion"),
        "hardware_version": val(info, "HardwareVersion"),
        "last_inform": device.get("_lastInform"),
        "registered": device.get("_registered"),
        "connection_request_url": val(mgmt, "ConnectionRequestURL"),
        "periodic_inform_interval": val(mgmt, "PeriodicInformInterval"),
        "optical_power": tree_get(device, "VirtualParameters.OpticalPower"),
        "general": {
            "manufacturer": val(info, "Manufacturer"),
            "manufacturer_oui": val(info, "ManufacturerOUI"),
            "model": val(info, "ModelName"),
            "software_version": val(info, "SoftwareVersion"),
            "hardware_version": val(info, "HardwareVersion"),
            "provisioning_code": val(info, "ProvisioningCode"),
            "serial_number": _serial,
            "gpon_serial": val(info, "X_HW_SerialNumber"),
            "cpu_usage": val(_sub(info, "ProcessStatus"), "CPUUsage") or val(info, "X_HW_CpuUsed"),
            "ram_total_kb": mem_total,
            "ram_free_kb": mem_free,
            "uptime": val(info, "UpTime"),
            "data_model": "TR-098 (InternetGatewayDevice)",
            "device_type": val(info, "DeviceType"),
            "access_type": val(info, "AccessType"),
            "led_switch": val(info, "X_HW_LedSwitch"),
            "device_log": val(info, "DeviceLog"),
        },
        "ppp": ppp_out,
        "ip": ip_out,
        "wlan": wlan_out,
        "lan": {
            "ip": ip_iface.get("ip"),
            "subnet": ip_iface.get("subnet"),
            "dhcp_enable": val(host_cfg, "DHCPServerEnable"),
            "dhcp_start": val(host_cfg, "MinAddress"),
            "dhcp_end": val(host_cfg, "MaxAddress"),
            "lease_time": val(host_cfg, "DHCPLeaseTime"),
            "dns_servers": val(host_cfg, "DNSServers"),
            "ip_routers": val(host_cfg, "IPRouters"),
            "domain_name": val(host_cfg, "DomainName"),
            "dhcp_relay": val(host_cfg, "DHCPRelay"),
        },
        "lan_ports": lan_ports,
        "hosts": hosts,
        "security": security,
        "fh_acl": _fh_acl_summary(igd, info),
        "voice": voice,
        "site_survey": survey,
    }
