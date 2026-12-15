"""Putaran 527 (C/D): JSON NBI bersarang dalam bukan RecursionError.

Badan respons GenieACS/proxy yang JSON-nya bersarang melampaui
batas rekursi parser membuat json.loads melempar RecursionError,
bukan ValueError. Cabang fallback teks _request_status hanya
menangkap ValueError, jadi galat mentah itu lolos dari kontrak
AcsError: job ACS tercatat "Internal error" dan panel TR-069
menjawab 500, padahal keadaan yang benar adalah ACS tidak
terbaca (transien), sama seperti badan bukan JSON. Pola yang
sama sudah ditutup di jalur body API dan sanitasi result job.
"""

import httpx
import pytest

from app.services.genieacs_service import AcsError, GenieAcsClient

# Jauh melampaui batas rekursi parser JSON, jauh di bawah
# plafon badan NBI: bentuk ini lolos gerbang ukuran.
NESTED_LIST = b"[" * 20000 + b"]" * 20000
NESTED_DICT = b'{"a":' * 20000 + b"1" + b"}" * 20000


def _client(body: bytes) -> GenieAcsClient:
    def handler(request):
        return httpx.Response(
            200, content=body,
            headers={"content-type": "application/json"})

    return GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [NESTED_LIST, NESTED_DICT], ids=["list", "dict"])
async def test_json_nbi_bersarang_dalam_acs_tidak_terbaca(body):
    with pytest.raises(AcsError) as caught:
        await _client(body).get_device("000AC2-ONT-TEST")
    assert caught.value.transient is True


@pytest.mark.asyncio
async def test_json_nbi_bersarang_dalam_task_tidak_diklaim_terkirim():
    with pytest.raises(AcsError) as caught:
        await _client(NESTED_DICT)._task(
            "000AC2-ONT-TEST", {"name": "reboot"})
    assert caught.value.transient is True


@pytest.mark.asyncio
async def test_json_nbi_normal_tetap_terparse():
    def handler(request):
        return httpx.Response(200, json=[{"_id": "000AC2-ONT-TEST"}])

    client = GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(handler))
    assert await client.get_device("000AC2-ONT-TEST") == {
        "_id": "000AC2-ONT-TEST"}
