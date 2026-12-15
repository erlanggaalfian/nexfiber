import configparser
import os
import warnings
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

_DEFAULT_SECRET = "change-me-in-production"


class Settings(BaseSettings):
    """App config: config.ini at $NEXFIBER_CONFIG (written by install.sh), else .env for dev."""

    # hide_input_in_errors: galat boot masuk journal, dan nilai
    # field di sini membawa password (database_url) dan secret;
    # pesan galat menyebut field dan sebabnya, tidak pernah
    # nilainya (putaran 634).
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str = "postgresql+asyncpg://nexfiber:nexfiber@localhost/nexfiber_db"
    app_secret_key: str = _DEFAULT_SECRET  # Fernet key for OLT credential encryption
    jwt_secret_key: str = _DEFAULT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_access_token_minutes: int = 60 * 8
    allow_write_commands: bool = True  # staging safety flag, PRD X.4
    cors_origins: list[str] = ["http://localhost:5173"]

    @field_validator("database_url")
    @classmethod
    def _database_url_postgres_asyncpg(cls, value: str) -> str:
        # Aplikasi ini Postgres-only (ARRAY, ENUM native, advisory
        # lock, LISTEN/NOTIFY), jadi satu-satunya URL yang bisa
        # bekerja adalah postgresql+asyncpg dengan nama database.
        # Sebelumnya URL standar tanpa +asyncpg (kesalahan salin
        # paling lazim) meledak ModuleNotFoundError psycopg2 saat
        # import db.py tanpa menyebut konfigurasi yang salah, dan
        # URL asyncpg tanpa nama database lolos boot lalu
        # menyambung ke database bernama user sehingga query
        # aplikasi gagal runtime (putaran 634, pola 629/633).
        # Nilai sah diteruskan apa adanya; pesan galat tidak
        # memuat URL karena URL membawa password database.
        try:
            url = make_url(value)
        except Exception:
            raise ValueError(
                "database_url bukan URL yang bisa dibaca; bentuknya "
                "postgresql+asyncpg://user:password@host:5432/"
                "nama_database") from None
        if (value != value.strip()
                or url.drivername != "postgresql+asyncpg"
                or not (url.database or "").strip()
                or (url.port is not None
                    and not 1 <= url.port <= 65535)):
            raise ValueError(
                "database_url harus postgresql+asyncpg dengan nama "
                "database dan port 1-65535, mis. "
                "postgresql+asyncpg://user:password@host:5432/"
                "nama_database")
        return value

    @field_validator("cors_origins")
    @classmethod
    def _cors_origins_exact(cls, value: list[str]) -> list[str]:
        # Starlette mencocokkan header Origin secara persis, jadi
        # entri berekor slash/path/query, berspasi, berhuruf besar
        # pada skema/host, atau berport bawaan eksplisit tidak
        # pernah cocok dan CORS mati diam-diam; entri "*" bersama
        # allow_credentials=True di main.py memantulkan Origin
        # situs mana pun beserta kredensialnya (putaran 635, pola
        # 629/633/634). Daftar kosong sah (tanpa CORS, frontend
        # seasal); entri sah diteruskan apa adanya.
        for origin in value:
            try:
                parts = urlsplit(origin)
                port = parts.port
            except ValueError:
                parts, port = None, None
            # urlsplit menormalkan skema/host ke huruf kecil, jadi
            # bentuk mentah dibandingkan dengan bentuk kanoniknya:
            # selisih apa pun (huruf besar, slash ekor, path,
            # userinfo, spasi) berarti tidak pernah sama dengan
            # header Origin.
            canonical = None
            if parts is not None and parts.hostname:
                host = (f"[{parts.hostname}]" if ":" in parts.hostname
                        else parts.hostname)
                canonical = f"{parts.scheme}://{host}"
                if port is not None:
                    canonical += f":{port}"
            if (parts is None
                    or origin != canonical
                    or parts.scheme not in ("http", "https")
                    or (port is not None and not 1 <= port <= 65535)
                    or (parts.scheme, port) in (("http", 80),
                                                 ("https", 443))):
                raise ValueError(
                    "cors_origins harus daftar origin persis bentuk "
                    "http://host:port atau https://host tanpa path, "
                    "spasi, port bawaan, atau '*', mis. "
                    "http://localhost:5173")
        return value

    @field_validator("jwt_algorithm")
    @classmethod
    def _jwt_algorithm_hmac(cls, value: str) -> str:
        # Kunci JWT aplikasi adalah string secret HMAC: algoritma
        # di luar keluarga HMAC (none, RS256/ES256, salah ketik,
        # huruf kecil) tidak pernah bisa menandatangani token dan
        # sebelumnya lolos boot lalu meledak InvalidKeyError/
        # NotImplementedError di jwt.encode pada setiap login
        # (500), bukan gagal boot yang menyebut field-nya
        # (putaran 633, pola secret kosong 607/629).
        if value not in ("HS256", "HS384", "HS512"):
            raise ValueError(
                "jwt_algorithm harus HS256, HS384, atau HS512")
        return value

    @field_validator("jwt_access_token_minutes", mode="before")
    @classmethod
    def _token_minutes_not_bool_float(cls, value):
        # Bool/float bukan umur token: True menjadi 1 menit dan
        # 60.0 menjadi 60 lewat koersi int longgar, padahal nilai
        # env yang sah selalu string digit atau int sejati.
        if isinstance(value, (bool, float)):
            raise ValueError(
                "jwt_access_token_minutes harus bilangan bulat menit")
        return value

    @field_validator("jwt_access_token_minutes")
    @classmethod
    def _token_minutes_usable(cls, value: int) -> int:
        # Menit <= 0 menerbitkan token yang sudah kedaluwarsa saat
        # login (login sukses, semua request berikutnya 401) dan
        # nilai raksasa meledak OverflowError di
        # now + timedelta(minutes=...) saat login; keduanya
        # sebelumnya lolos boot diam-diam (putaran 633). Plafon
        # sepuluh tahun jauh di atas umur token wajar mana pun:
        # di atasnya hampir pasti salah satuan (detik/milidetik
        # diketik sebagai menit) dan token praktis tidak pernah
        # kedaluwarsa.
        if not 1 <= value <= 60 * 24 * 365 * 10:
            raise ValueError(
                "jwt_access_token_minutes harus 1 sampai "
                f"{60 * 24 * 365 * 10} menit")
        return value

    @field_validator("app_secret_key", "jwt_secret_key")
    @classmethod
    def _secret_not_empty(cls, value: str) -> str:
        # Secret kosong/blank adalah secret yang diketahui publik
        # (JWT bisa dipalsukan, kredensial OLT terdekripsi).
        # _from_ini sudah menolaknya di config.ini (putaran 607),
        # tetapi jalur env/.env lolos diam-diam, bahkan tanpa
        # peringatan secret default di bawah karena nilainya
        # bukan default (putaran 629). Gerbang di model menilai
        # kedua jalur dengan aturan yang sama; nilai berisi
        # diteruskan apa adanya (spasi tepi bagian dari kunci
        # yang sudah hidup, men-strip-nya mengubah kuncinya).
        if not value.strip():
            raise ValueError(
                "secret kosong; isi dengan nilai acak")
        return value


def _from_ini(path: str) -> dict:
    # interpolation=None (putaran 607): nilai config adalah literal,
    # bukan templat. Interpolasi bawaan configparser membuat URL
    # database ber-password percent-encoded (%40) meledak
    # InterpolationSyntaxError yang pesannya memuat potongan
    # password, dan secret ber-% berubah atau gagal dibaca.
    ini = configparser.ConfigParser(interpolation=None)
    if not ini.read(path):
        raise RuntimeError(f"NEXFIBER_CONFIG={path} tidak bisa dibaca")
    # Kunci/section tak dikenal ditolak (putaran 638): sesudah
    # putaran 636/637 semua field Settings dibaca dari sini,
    # tetapi kunci salah ketik (allow_write_command = false)
    # atau salah section tetap diabaikan diam-diam, jadi flag
    # keselamatan yang dikira operator mati tetap True (gagal
    # terbuka). install.sh hanya menulis kunci di daftar ini,
    # jadi kunci di luarnya adalah kesalahan ketik/tempat, bukan
    # konfigurasi sah. Pesan menyebut section.kunci saja, tidak
    # pernah nilainya: kunci secret yang salah ketik membawa
    # nilai secret sungguhan. [DEFAULT] ikut ditolak karena
    # configparser mewariskannya ke semua section.
    dikenal = {
        "database": {"url"},
        "app": {"secret_key", "app_secret_key", "jwt_secret_key",
                "allow_write_commands", "jwt_algorithm",
                "jwt_access_token_minutes", "cors_origins"},
    }
    asing = [f"DEFAULT.{kunci}" for kunci in ini.defaults()]
    for section in ini.sections():
        asing += [f"{section}.{kunci}" for kunci in ini.options(section)
                  if kunci not in dikenal.get(section, set())
                  and kunci not in ini.defaults()]
    if asing:
        raise RuntimeError(
            "kunci config.ini di luar daftar: "
            + ", ".join(sorted(asing))
            + "; periksa ejaan dan section-nya "
              "([database] url, [app] secret_key/app_secret_key/"
              "jwt_secret_key/allow_write_commands/jwt_algorithm/"
              "jwt_access_token_minutes/cors_origins)")
    # Kompatibel ke belakang: config.ini lama hanya punya satu secret_key, dan
    # kedua keperluan memakai nilai itu. Instalasi baru boleh memisahkan dengan
    # menulis app_secret_key dan/atau jwt_secret_key di [app]; kunci yang tidak
    # ditulis jatuh kembali ke secret_key. Memisahkan keduanya disarankan karena
    # bocornya satu sisi tidak lagi otomatis membocorkan sisi lainnya.
    # secret_key lama sendiri opsional (putaran 607): install.sh menulis
    # hanya dua kunci terpisah, dan menuntut secret_key tanpa fallback
    # membuat instalasi baru meledak NoOptionError saat boot.
    secret = ini.get("app", "secret_key", fallback=None)
    values = {"database_url": ini.get("database", "url"),
              "app_secret_key": ini.get("app", "app_secret_key", fallback=secret),
              "jwt_secret_key": ini.get("app", "jwt_secret_key", fallback=secret)}
    # Flag keselamatan staging (putaran 636): kunci ini sebelumnya
    # tidak dibaca dari config.ini sama sekali, jadi
    # allow_write_commands = false di [app] diabaikan diam-diam dan
    # perintah tulis ke OLT tetap terbuka (gagal terbuka). Kunci
    # yang ditulis diteruskan apa adanya ke Settings: pydantic
    # menerima true/false/1/0/yes/no/on/off dan menolak nilai tak
    # dikenal dengan galat boot yang menyebut field-nya. Kunci yang
    # tidak ditulis tidak dimasukkan, supaya env/.env dan default
    # tetap berlaku seperti sebelumnya; kunci yang ditulis menang
    # atas env karena config.ini sumber kebenaran produksi.
    allow_write = ini.get("app", "allow_write_commands", fallback=None)
    if allow_write is not None:
        values["allow_write_commands"] = allow_write
    # Tiga kunci opsional [app] lain dengan bentuk senyap yang sama
    # (putaran 637): jwt_algorithm, jwt_access_token_minutes, dan
    # cors_origins sebelumnya tidak dibaca dari config.ini, jadi
    # nilai non-default diabaikan diam-diam dan nilai tak sah yang
    # seharusnya gagal boot menurut validator Settings (putaran
    # 633/635) tidak pernah sampai ke validator. Pola sama seperti
    # allow_write_commands: kunci yang ditulis diteruskan apa
    # adanya (validator menilai, tak sah gagal boot menyebut
    # field-nya tanpa membocorkan nilai), kunci yang tidak ditulis
    # tidak dimasukkan supaya env/.env dan default tetap berlaku,
    # dan kunci tertulis menang atas env karena config.ini sumber
    # kebenaran produksi.
    for key in ("jwt_algorithm", "jwt_access_token_minutes"):
        value = ini.get("app", key, fallback=None)
        if value is not None:
            values[key] = value
    cors = ini.get("app", "cors_origins", fallback=None)
    if cors is not None:
        # Format ini: daftar dipisah koma, spasi di sekitar koma
        # adalah pemisah format. Nilai kosong berarti daftar kosong
        # (tanpa CORS, frontend seasal), keadaan sah menurut
        # validator dan cara operator mencabut default localhost.
        # Entri kosong dari koma berlebih diteruskan apa adanya
        # supaya validator menolaknya, bukan dibuang diam-diam.
        values["cors_origins"] = (
            [origin.strip() for origin in cors.split(",")]
            if cors.strip() else [])
    for key in ("app_secret_key", "jwt_secret_key"):
        if not (values[key] or "").strip():
            # Secret hilang/kosong bukan secret default diam-diam:
            # nilai kosong adalah secret yang diketahui publik
            # (JWT bisa dipalsukan, kredensial OLT terdekripsi).
            # Nama kunci disebut, nilainya tidak pernah.
            raise RuntimeError(
                f"{key} kosong atau tidak ada di config.ini; "
                f"isi {key} (atau secret_key lama) dengan nilai acak")
    return values

_ini_path = os.environ.get("NEXFIBER_CONFIG")
settings = Settings(**_from_ini(_ini_path)) if _ini_path else Settings()

if _ini_path and (settings.app_secret_key == _DEFAULT_SECRET
                  or settings.jwt_secret_key == _DEFAULT_SECRET):
    # Mode instalasi (config.ini dipakai) tidak boleh boot dengan secret publik
    # yang dikenal dari repo: JWT bisa dipalsukan dan kredensial OLT terdekripsi.
    raise RuntimeError(
        "Secret masih default 'change-me-in-production' di config.ini; "
        "isi app_secret_key/jwt_secret_key (atau secret_key) dengan nilai acak")
if not _ini_path and (settings.app_secret_key == _DEFAULT_SECRET
                      or settings.jwt_secret_key == _DEFAULT_SECRET):
    warnings.warn(
        "Secret masih default (mode dev tanpa config.ini); jangan dipakai di produksi",
        UserWarning, stacklevel=2)
