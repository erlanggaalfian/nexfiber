"""Putaran 352 E/F: kunci cache tick SSE tidak dikompilasi ulang.

_scope_cache_key mengompilasi statement scope SQLAlchemy dengan
literal_binds pada tiap tick stream (1 detik per stream, terukur
sekitar 605 us per kompilasi untuk scope admin biasa), padahal
objek scope yang sama dipakai stream yang sama tick demi tick
sampai validasi ulang 60 detik menggantinya. Kunci hasil
kompilasi kini di-cache per identitas objek scope.
"""

from types import SimpleNamespace

from app.core.rbac import scope_olt_ids
from app.services import job_service


class _FakeScope:
    def __init__(self, label):
        self.label = label
        self.compiles = 0

    def compile(self, compile_kwargs=None):
        self.compiles += 1
        assert compile_kwargs == {"literal_binds": True}
        return self.label


def test_kunci_scope_sama_hanya_dikompilasi_sekali():
    scope = _FakeScope("scope-a")
    first = job_service._scope_cache_key(scope)
    for _ in range(10):
        assert job_service._scope_cache_key(scope) == first
    assert scope.compiles == 1


def test_kunci_scope_berbeda_tidak_tertukar():
    a = _FakeScope("scope-a")
    b = _FakeScope("scope-b")
    assert job_service._scope_cache_key(a) == "scope-a"
    assert job_service._scope_cache_key(b) == "scope-b"
    assert job_service._scope_cache_key(a) == "scope-a"
    assert a.compiles == 1
    assert b.compiles == 1


def test_kunci_scope_nyata_sama_dengan_kompilasi_langsung():
    scope = scope_olt_ids(
        SimpleNamespace(role="admin", id=5, admin_id=None))
    expected = str(scope.compile(
        compile_kwargs={"literal_binds": True}))
    assert job_service._scope_cache_key(scope) == expected
    assert job_service._scope_cache_key(scope) == expected
    assert job_service._scope_cache_key(None) == "all"


def test_kunci_scope_gagal_kompilasi_tetap_none_dan_tercache():
    class _BrokenScope:
        def __init__(self):
            self.compiles = 0

        def compile(self, compile_kwargs=None):
            self.compiles += 1
            raise RuntimeError("tidak bisa dikompilasi")

    scope = _BrokenScope()
    assert job_service._scope_cache_key(scope) is None
    assert job_service._scope_cache_key(scope) is None
    assert scope.compiles == 1


def test_reset_conftest_mengosongkan_cache_kunci_scope():
    from conftest import reset_module_caches

    job_service._scope_cache_key(_FakeScope("scope-x"))
    reset_module_caches()
    cache = getattr(job_service, "_scope_key_cache", None)
    assert cache is not None
    assert cache == {}
