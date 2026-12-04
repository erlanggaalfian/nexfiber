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

import json
import re
from urllib.parse import quote, urlparse

import httpx

from app.core.exceptions import DriverError

DEFAULT_NBI_URL = "http://127.0.0.1:7559"
# URL CWMP yang dilihat ONU: operator mengisinya di pengaturan TR-069
# (alamat publik ACS); bawaan loopback hanya penanda belum diatur.
DEFAULT_CWMP_URL = "http://127.0.0.1:7547"

_SERIAL_RE = re.compile(r"[^A-Za-z0-9_-]")


class AcsError(DriverError):
    """GenieACS tidak terjangkau atau menolak permintaan NBI."""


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
    """Instance numerik sebuah objek TR-069 (kunci '_' adalah metadata)."""
    if not isinstance(node, dict):
        return []
    out = []
    for key, value in node.items():
        if key.startswith("_") or not isinstance(value, dict):
            continue
        out.append((key, value))
    return sorted(out, key=lambda kv: (len(kv[0]), kv[0]))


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
        try:
            async with httpx.AsyncClient(
                    base_url=self._base, timeout=timeout,
                    transport=self._transport) as client:
                resp = await client.request(method, path, json=body)
        except httpx.HTTPError as exc:
            raise AcsError(
                f"GenieACS NBI tidak terjangkau: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise AcsError(
                f"GenieACS NBI menjawab HTTP {resp.status_code} untuk {method} {path}")
        if not resp.content:
            return resp.status_code, ""
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, resp.text

    async def list_devices(self) -> list[dict]:
        proj = ("InternetGatewayDevice.DeviceInfo.Manufacturer,"
                "InternetGatewayDevice.DeviceInfo.ModelName,"
                "InternetGatewayDevice.DeviceInfo.ProductClass,"
                "InternetGatewayDevice.DeviceInfo.SerialNumber,"
                "InternetGatewayDevice.DeviceInfo.SoftwareVersion,"
                "VirtualParameters.OpticalPower,_lastInform,_registered")
        data = await self._request(
            "GET", f"/devices/?query={quote(json.dumps({}))}&projection={proj}")
        return data if isinstance(data, list) else []

    async def get_device(self, device_id: str) -> dict | None:
        q = quote(json.dumps({"_id": device_id}))
        data = await self._request("GET", f"/devices/?query={q}")
        if isinstance(data, list) and data:
            return data[0]
        return None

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
        return any(w and w in device_id for w in want)

    async def find_device_id(self, serial: str) -> str | None:
        serial = _clean_serial(serial)
        if not serial:
            return None
        candidates = [serial]
        alt = alt_serial(serial)
        if alt and alt != serial:
            candidates.append(alt)
        for s in candidates:
            try:
                data = await self._request("GET", f"/devices/{quote(s, safe='')}")
            except AcsError:
                data = None
            if isinstance(data, dict) and data.get("_id") \
                    and self.serial_matches(serial, data):
                return data["_id"]
            for root in ("InternetGatewayDevice", "Device"):
                q = quote(json.dumps({f"{root}.DeviceInfo.SerialNumber._value": s}))
                try:
                    arr = await self._request(
                        "GET", f"/devices/?query={q}&projection=_id")
                except AcsError:
                    arr = None
                if isinstance(arr, list) and arr and arr[0].get("_id"):
                    # Hasil query projection hanya membawa _id: verifikasi
                    # serial penuh device-nya sebelum dipercaya, sama
                    # seperti jalur suffix. Query SerialNumber seharusnya
                    # eksak, tetapi jawaban ACS tidak boleh dipercaya
                    # buta untuk aksi tulis ke perangkat.
                    raw = await self.get_device(arr[0]["_id"])
                    if self.serial_matches(serial, raw):
                        return arr[0]["_id"]
        # Cadangan terakhir: kandidat dari 8 karakter ekor nomor seri
        # pada _id, tetapi kandidat hanya diterima sesudah serial penuh
        # device terbukti cocok. Kecocokan substring saja bisa mengenai
        # device pelanggan lain yang ekor serialnya sama.
        suffix = serial[-8:].upper()
        try:
            all_devs = await self._request("GET", "/devices/?projection=_id")
        except AcsError:
            return None
        if isinstance(all_devs, list):
            for dev in all_devs:
                candidate = str(dev.get("_id", ""))
                if suffix in candidate.upper():
                    raw = await self.get_device(candidate)
                    if self.serial_matches(serial, raw):
                        return candidate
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

    async def reboot(self, device_id: str):
        return await self._task(device_id, {"name": "reboot"})

    async def factory_reset(self, device_id: str):
        return await self._task(device_id, {"name": "factoryReset"})

    async def refresh(self, device_id: str, object_name: str = ""):
        return await self._task(
            device_id, {"name": "refreshObject", "objectName": object_name})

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
        _require_igd_path(object_name)
        return await self._task(
            device_id, {"name": "deleteObject", "objectName": object_name},
            timeout=45.0)

    async def delete_device(self, device_id: str):
        return await self._request(
            "DELETE", f"/devices/{quote(device_id, safe='')}")

    async def faults(self, limit: int = 50) -> list[dict]:
        q = quote(json.dumps({}))
        data = await self._request(
            "GET", f"/faults/?query={q}&limit={int(limit)}")
        return data if isinstance(data, list) else []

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
        nbi_port = parsed.port or 7559
        services = {}
        for key, name, port in (("cwmp", "CWMP", 7547),
                                ("nbi", "NBI API", nbi_port),
                                ("fs", "File Server", 7567)):
            code = 0
            try:
                async with httpx.AsyncClient(
                        timeout=3.0, transport=self._transport) as client:
                    resp = await client.head(f"{scheme}://{host}:{port}/")
                    code = resp.status_code
            except httpx.HTTPError:
                code = 0
            services[key] = {"name": name, "port": port,
                             "status": "running" if code > 0 else "down",
                             "http_code": code}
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


def _require_igd_path(path: str) -> None:
    if not path.startswith("InternetGatewayDevice."):
        raise AcsError(f"Path TR-069 tidak valid: {path}")
    last = path.rsplit(".", 1)[-1]
    if last.isdigit():
        raise AcsError(f"Path TR-069 tidak lengkap (kurang nama field): {path}")


def _cast(value, cast: str):
    if cast == "int":
        return int(value)
    if cast == "bool":
        return value in (True, 1, "1", "true", "True")
    return value


# Peta field PPP/WLAN dari SmartOLT: kunci UI -> (path, tipe XSD, cast).
# Urutan dict = urutan task (auto_channel sebelum channel, dsb).
PPP_FIELDS = {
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
}

IP_FIELDS = {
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
    sent: list[str] = []
    queued: list[str] = []
    failed: list[str] = []
    for key, (suffix, typ, cast) in field_map.items():
        if key not in fields or fields[key] in (None, ""):
            continue
        try:
            value = _cast(fields[key], cast)
        except (TypeError, ValueError):
            failed.append(key)
            continue
        try:
            if await client.set_params(device_id, {f"{base}.{suffix}": (value, typ)}):
                queued.append(key)
            else:
                sent.append(key)
        except AcsError:
            failed.append(key)
    return {"sent": sent, "queued": queued, "failed": failed}


async def edit_ppp_params(client: GenieAcsClient, device_id: str,
                          fields: dict, base: str | None = None) -> dict:
    base = base or ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
                    ".WANPPPConnection.1")
    result = await _send_per_field(client, device_id, base, PPP_FIELDS, fields)
    # VLAN juga ke parameter standar: device non-Huawei (FiberHome) tidak
    # membaca X_HW_VLAN, hanya VLANID/VLANEnable native.
    if fields.get("vlan") not in (None, ""):
        try:
            vlan = int(fields["vlan"])
            queued = await client.set_params(
                device_id, {f"{base}.VLANID": (vlan, "xsd:unsignedInt")})
            queued = await client.set_params(
                device_id, {f"{base}.VLANEnable": (True, "xsd:boolean")}) or queued
            if queued and "vlan" in result["sent"]:
                result["sent"].remove("vlan")
                result["queued"].append("vlan")
        except (AcsError, TypeError, ValueError):
            if "vlan" not in result["failed"]:
                result["failed"].append("vlan")
    return result


async def edit_wlan_params(client: GenieAcsClient, device_id: str,
                           fields: dict, wlan_index: int = 1) -> dict:
    base = f"InternetGatewayDevice.LANDevice.1.WLANConfiguration.{wlan_index}"
    return await _send_per_field(client, device_id, base, WLAN_FIELDS, fields)


async def edit_ip_params(client: GenieAcsClient, device_id: str,
                         fields: dict, base: str) -> dict:
    return await _send_per_field(client, device_id, base, IP_FIELDS, fields)


async def edit_generic_params(client: GenieAcsClient, device_id: str,
                              items: list[dict]) -> dict:
    """Satu task untuk semua field generik (path divalidasi whitelist)."""
    param_values: dict = {}
    failed: list[str] = []
    for item in items:
        path = str(item.get("path") or "")
        try:
            _require_igd_path(path)
        except AcsError:
            failed.append(path or "(path kosong)")
            continue
        typ = str(item.get("type") or "xsd:string")
        raw = item.get("value", "")
        try:
            if typ in ("xsd:unsignedInt", "xsd:int"):
                value = int(raw)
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
        return {"sent": [], "queued": sorted(param_values), "failed": []}
    return {"sent": sorted(param_values), "queued": [], "failed": []}


def find_wan_instances(device: dict) -> dict:
    """Semua instance WAN PPP/IP di pohon device (indeks apa pun)."""
    igd = device.get("InternetGatewayDevice") or {}
    ppp_list, ip_list = [], []
    for wd_key, wd in _instances(igd.get("WANDevice")):
        for wcd_key, wcd in _instances(wd.get("WANConnectionDevice")):
            for idx, conn in _instances(wcd.get("WANPPPConnection")):
                ppp_list.append({
                    "path": (f"InternetGatewayDevice.WANDevice.{wd_key}"
                             f".WANConnectionDevice.{wcd_key}.WANPPPConnection.{idx}"),
                    "node": conn,
                })
            for idx, conn in _instances(wcd.get("WANIPConnection")):
                ip_list.append({
                    "path": (f"InternetGatewayDevice.WANDevice.{wd_key}"
                             f".WANConnectionDevice.{wcd_key}.WANIPConnection.{idx}"),
                    "node": conn,
                })
    return {"ppp": ppp_list, "ip": ip_list}


def device_summary(device: dict) -> dict:
    """Ringkasan device ACS untuk API (tanpa password WiFi/PPPoE)."""
    igd = device.get("InternetGatewayDevice") or {}
    info = igd.get("DeviceInfo") or {}

    def val(node, key):
        item = (node or {}).get(key)
        return item.get("_value") if isinstance(item, dict) else None

    wan = find_wan_instances(device)
    ppp_out = []
    for entry in wan["ppp"]:
        node = entry["node"]
        ppp_out.append({
            "path": entry["path"],
            "name": val(node, "Name"),
            "username": val(node, "Username"),
            "connection_status": val(node, "ConnectionStatus"),
            "external_ip": val(node, "ExternalIPAddress"),
            "vlan": val(node, "X_HW_VLAN") or val(node, "VLANID"),
            "nat": val(node, "NATEnabled"),
        })
    ip_out = []
    for entry in wan["ip"]:
        node = entry["node"]
        ip_out.append({
            "path": entry["path"],
            "name": val(node, "Name"),
            "connection_type": val(node, "ConnectionType"),
            "addressing_type": val(node, "AddressingType"),
            "external_ip": val(node, "ExternalIPAddress"),
            "connection_status": val(node, "ConnectionStatus"),
            "vlan": val(node, "X_HW_VLAN") or val(node, "VLANID"),
        })
    wlan_out = []
    lan = igd.get("LANDevice", {}).get("1", {}) if isinstance(igd.get("LANDevice"), dict) else {}
    for idx, node in _instances(lan.get("WLANConfiguration")):
        wlan_out.append({
            "index": int(idx) if idx.isdigit() else idx,
            "ssid": val(node, "SSID"),
            "enable": val(node, "Enable"),
            "channel": val(node, "Channel"),
            "auto_channel": val(node, "AutoChannelEnable"),
            "standard": val(node, "Standard") or val(node, "X_HW_Standard"),
            "ssid_broadcast": val(node, "SSIDAdvertisementEnabled"),
            "tx_power": val(node, "TransmitPower"),
            "max_devices": val(node, "X_HW_AssociateNum"),
            "wmm": val(node, "WMMEnable"),
        })
    host_cfg = lan.get("LANHostConfigManagement") or {}
    ip_iface = {}
    for _idx, node in _instances(host_cfg.get("IPInterface")):
        ip_iface = {"ip": val(node, "IPInterfaceIPAddress"),
                    "subnet": val(node, "IPInterfaceSubnetMask")}
        break
    mgmt = igd.get("ManagementServer") or {}
    return {
        "device_id": device.get("_id"),
        "manufacturer": val(info, "Manufacturer"),
        "model": val(info, "ModelName"),
        "product_class": val(info, "ProductClass"),
        "serial_number": val(info, "SerialNumber"),
        "software_version": val(info, "SoftwareVersion"),
        "hardware_version": val(info, "HardwareVersion"),
        "last_inform": device.get("_lastInform"),
        "registered": device.get("_registered"),
        "connection_request_url": val(mgmt, "ConnectionRequestURL"),
        "periodic_inform_interval": val(mgmt, "PeriodicInformInterval"),
        "optical_power": tree_get(device, "VirtualParameters.OpticalPower"),
        "ppp": ppp_out,
        "ip": ip_out,
        "wlan": wlan_out,
        "lan": {
            "ip": ip_iface.get("ip"),
            "subnet": ip_iface.get("subnet"),
            "dhcp_enable": val(host_cfg, "DHCPServerEnable"),
            "dhcp_start": val(host_cfg, "MinAddress"),
            "dhcp_end": val(host_cfg, "MaxAddress"),
        },
    }
