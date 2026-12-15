"""Putaran 530 (C/D): charset NBI bukan encoding teks bukan LookupError.

Badan respons GenieACS/proxy bukan JSON dengan header
charset codec non-teks Python (zip, base64) atau codec yang
menolak errors="replace" (idna) membuat decode fallback
_request_status melempar LookupError/UnicodeError mentah.
Galat itu lolos dari kontrak AcsError: job ACS tercatat
"Internal error" dan panel TR-069 menjawab 500, padahal
keadaan yang benar adalah ACS tidak terbaca (transien),
sama seperti badan bukan JSON bercharset normal.
"""

import httpx
import pytest

from app.services.genieacs_service import AcsError, GenieAcsClient


def _client(charset: str) -> GenieAcsClient:
    def handler(request):
        return httpx.Response(
            200, content=b"not json",
            headers={"content-type": f"text/plain; charset={charset}"})

    return GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
@pytest.mark.parametrize("charset", ["zip", "base64", "idna"])
async def test_charset_nbi_bukan_teks_acs_tidak_terbaca(charset):
    with pytest.raises(AcsError) as caught:
        await _client(charset).get_device("000AC2-ONT-TEST")
    assert caught.value.transient is True


@pytest.mark.asyncio
async def test_charset_nbi_bukan_teks_task_tidak_diklaim_terkirim():
    with pytest.raises(AcsError) as caught:
        await _client("zip")._task(
            "000AC2-ONT-TEST", {"name": "reboot"})
    assert caught.value.transient is True


@pytest.mark.asyncio
async def test_badan_bukan_json_charset_normal_tetap_teks():
    status, payload = await _client("utf-8")._request_status(
        "GET", "/devices/")
    assert (status, payload) == (200, "not json")
