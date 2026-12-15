#!/bin/bash
# Nexfiber — update rilis setelah git pull. Jalankan dari folder source.
# Urutan aman: hentikan service -> backup kode + config + DB -> rsync (dengan
# --delete supaya file sumber yang dihapus tidak tertinggal) -> dependency ->
# migrasi -> build -> start -> health check. Bila health check gagal, kode
# lama di-restore dan service di-restart; DB TIDAK di-rollback otomatis
# (restore dari pg_dump di bawah bila perlu).
set -e
# File backup (dump DB, salinan config) hanya boleh dibaca pemilik + grup.
# Bind address TIDAK diubah update ini: update.sh tidak menulis ulang unit
# systemd, jadi pilihan bind dari install.sh (default IP LAN, bukan 0.0.0.0)
# bertahan. Health check di bawah membaca bind itu dari unit yang terinstal.
umask 027

RED='\033[1;31m'; GREEN='\033[1;32m'; YELLOW='\033[1;33m'; CYAN='\033[1;36m'; NC='\033[0m'
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/nexfiber"
CONFIG_DIR="/etc/nexfiber"
BACKUP_DIR="/var/backups/nexfiber"
APP_SYSTEM_USER="nexfiber"
APP_PORT="8088"

if [ "$(id -u)" -ne 0 ]; then
    echo -e "${RED}Jalankan dengan root/sudo: sudo bash update.sh${NC}"
    exit 1
fi
if [ ! -d "$APP_DIR" ] || [ ! -f "$CONFIG_DIR/config.ini" ]; then
    echo -e "${RED}${APP_DIR} atau ${CONFIG_DIR}/config.ini tidak ada. Jalankan install.sh dulu.${NC}"
    exit 1
fi
if ! command -v node &>/dev/null || ! command -v npm &>/dev/null; then
    echo -e "${RED}Node.js/npm tidak ditemukan. Instal Node.js dulu, lalu jalankan lagi update.sh.${NC}"
    exit 1
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
APP_BACKUP="$BACKUP_DIR/app-$STAMP"
# Trap ERR: kegagalan apa pun setelah backup lengkap (pip/migrasi/build/start)
# harus mengembalikan service lama, bukan membiarkan service mati dengan kode
# setengah ter-update. BACKUP_DONE hanya diset setelah backup kode + config +
# dump DB selesai, supaya trap tidak me-restore dari backup yang belum lengkap
# (kegagalan selama backup sendiri berarti kode lama belum tersentuh, cukup
# restart service). Rollback konsisten yang dipilih: restore kode sumber dari
# backup; venv/dist TIDAK ikut di-backup (lihat docs/db-maintenance.md §4).
BACKUP_DONE=0
# --- BEGIN trap pemulihan update (diuji backend/tests/test_round517_ab.py) ---
# Pemulihan yang sama untuk kegagalan perintah (ERR) DAN sinyal HUP/INT/TERM.
# Insiden 2026-12-14: deploy terputus SSH di [0/5] sesudah service berhenti;
# trap ERR saja tidak jalan saat bash menerima HUP, service tetap mati
# sampai deploy diulang manual. Sinyal diabaikan selama pemulihan berjalan
# supaya sinyal kedua tidak memotong restore/start di tengah jalan, dan trap
# ERR dimatikan di dalam pemulihan supaya tidak rekursi. Restore idempoten
# (sumber dan tujuan sama), jadi pemulihan yang terpicu ulang oleh sinyal di
# tengah pemulihan ERR tetap menyelesaikan restore + start.
CHILD_PID=""
recover_service() {
    trap - ERR
    echo -e "${RED}Update gagal di tengah jalan — mengembalikan service lama...${NC}"
    if [ "$BACKUP_DONE" = "1" ] && [ -d "$APP_BACKUP" ]; then
        rsync -a --delete --exclude 'venv/' --exclude 'node_modules/' --exclude 'dist/' --exclude '__pycache__/' \
            "$APP_BACKUP/" "$APP_DIR/" 2>/dev/null || true
        chown -R "$APP_SYSTEM_USER:$APP_SYSTEM_USER" "$APP_DIR" 2>/dev/null || true
        echo -e "${RED}Kode lama di-restore dari ${APP_BACKUP}. DB TIDAK di-rollback otomatis.${NC}"
    fi
    systemctl start nexfiber-api nexfiber-worker 2>/dev/null || true
}
on_error() {
    local rc=$?
    [ "$rc" -eq 0 ] && rc=1
    recover_service
    exit "$rc"
}
# Bunuh pohon proses child (npm/pip/alembic punya anak sendiri) supaya tidak
# ada yang masih menulis saat restore berjalan. TERM dulu, beri tenggang,
# lalu KILL bila masih hidup.
kill_child_tree() {
    local pid="$1" sig="$2" child
    for child in $(pgrep -P "$pid" 2>/dev/null || true); do
        kill_child_tree "$child" "$sig"
    done
    kill -"$sig" "$pid" 2>/dev/null || true
}
on_signal() {
    local code="$1" i
    trap '' HUP INT TERM
    trap - ERR
    echo -e "${RED}Update terputus sinyal — mengembalikan service lama...${NC}"
    if [ -n "$CHILD_PID" ]; then
        kill_child_tree "$CHILD_PID" TERM
        for i in $(seq 1 50); do
            kill -0 "$CHILD_PID" 2>/dev/null || break
            sleep 0.1
        done
        if kill -0 "$CHILD_PID" 2>/dev/null; then
            kill_child_tree "$CHILD_PID" KILL
        fi
        wait "$CHILD_PID" 2>/dev/null || true
        CHILD_PID=""
    fi
    recover_service
    exit "$code"
}
# Langkah panjang dijalankan di background lalu di-wait: bash menunda trap
# sinyal sampai child foreground selesai (pg_dump/npm bisa menit), tetapi
# trap memotong `wait` seketika. Kode keluar child diteruskan apa adanya
# supaya set -e + trap ERR tetap bekerja seperti perintah foreground biasa.
run_step() {
    local rc=0
    "$@" &
    CHILD_PID=$!
    wait "$CHILD_PID" || rc=$?
    CHILD_PID=""
    return "$rc"
}
trap on_error ERR
trap 'on_signal 129' HUP
trap 'on_signal 130' INT
trap 'on_signal 143' TERM
# --- END trap pemulihan update ---
DB_NAME="$(grep -E '^url[[:space:]]*=' "$CONFIG_DIR/config.ini" | sed 's/.*\///; s/?.*//; s/#.*//')"
DB_DUMP="$BACKUP_DIR/db-$DB_NAME-$STAMP.sql"

echo -e "${CYAN}[0/5]${NC} Hentikan service + backup..."
# Unit lama (sebelum 2026-12-03) tidak punya batas graceful shutdown:
# uvicorn menggantung menunggu koneksi SSE /api/stream/jobs sampai systemd
# membunuh proses. Tambahkan flag + TimeoutStopSec secara idempoten sebelum
# stop, supaya stop jalan ini juga sudah berbatas.
API_UNIT="/etc/systemd/system/nexfiber-api.service"
WORKER_UNIT="/etc/systemd/system/nexfiber-worker.service"
if [ -f "$API_UNIT" ] && ! grep -q "timeout-graceful-shutdown" "$API_UNIT"; then
    sed -i 's|^ExecStart=.*uvicorn.*|& --timeout-graceful-shutdown 10|' "$API_UNIT"
fi
for unit in "$API_UNIT" "$WORKER_UNIT"; do
    if [ -f "$unit" ] && ! grep -q "^TimeoutStopSec=" "$unit"; then
        sed -i '/^ExecStart=/a TimeoutStopSec=30' "$unit"
    fi
done
systemctl daemon-reload 2>/dev/null || true
run_step systemctl stop nexfiber-api nexfiber-worker 2>/dev/null || true
mkdir -p "$BACKUP_DIR"
run_step rsync -a --exclude 'venv/' --exclude 'node_modules/' --exclude 'dist/' --exclude '__pycache__/' \
    "$APP_DIR/" "$APP_BACKUP/"
cp "$CONFIG_DIR/config.ini" "$BACKUP_DIR/config.ini.$STAMP"
chmod 640 "$BACKUP_DIR/config.ini.$STAMP"
# pg_dump WAJIB: tidak ada flag operator untuk melewatinya, jadi bila pg_dump
# tidak tersedia atau nama DB tidak terbaca, update dibatalkan sebelum
# perubahan apa pun (service di-restart kembali di bawah).
if ! command -v pg_dump &>/dev/null || [ -z "$DB_NAME" ]; then
    echo -e "${RED}pg_dump tidak tersedia / nama DB tidak terbaca — update dibatalkan TANPA backup DB.${NC}"
    systemctl start nexfiber-api nexfiber-worker 2>/dev/null || true
    exit 1
fi
if ! run_step sudo -u postgres pg_dump "$DB_NAME" > "$DB_DUMP" 2>/dev/null; then
    echo -e "${RED}pg_dump gagal untuk database ${DB_NAME} — update dibatalkan SEBELUM perubahan apa pun.${NC}"
    systemctl start nexfiber-api nexfiber-worker 2>/dev/null || true
    exit 1
fi
chmod 640 "$DB_DUMP"
echo -e "${YELLOW}Backup DB: ${DB_DUMP} (restore: sudo -u postgres psql ${DB_NAME} < ${DB_DUMP})${NC}"
BACKUP_DONE=1

echo -e "${CYAN}[1/5]${NC} Sinkronkan kode ke ${APP_DIR}..."
run_step rsync -a --delete --exclude '.git/' --exclude 'venv/' --exclude 'node_modules/' --exclude '__pycache__/' --exclude 'dist/' \
    "$SCRIPT_DIR/" "$APP_DIR/"
run_step chown -R "$APP_SYSTEM_USER:$APP_SYSTEM_USER" "$APP_DIR"

echo -e "${CYAN}[2/5]${NC} Update dependency Python..."
run_step "$APP_DIR/venv/bin/pip" install -r "$APP_DIR/backend/requirements.txt" -q

echo -e "${CYAN}[3/5]${NC} Migrasi database (alembic upgrade head)..."
run_step bash -c 'cd "$1" && NEXFIBER_CONFIG="$2" "$3" upgrade head' _ "$APP_DIR/backend" "$CONFIG_DIR/config.ini" "$APP_DIR/venv/bin/alembic"

echo -e "${CYAN}[4/5]${NC} Build ulang frontend..."
run_step bash -c 'cd "$1" && npm ci -q && npm run build' _ "$APP_DIR/frontend"
# umask 027 membuat artefak build 640; service (User=nexfiber) harus bisa baca.
chmod -R a+rX "$APP_DIR/frontend/dist"

echo -e "${CYAN}[5/5]${NC} Start service..."
run_step systemctl start nexfiber-api nexfiber-worker

# Bind dari unit terinstal (bukan asumsi 127.0.0.1): instalasi LAN-only
# mengikat IP LAN, dan health check ke loopback akan gagal padahal API sehat.
BIND_HOST="$(sed -n 's/.*--host \([^ ]*\).*/\1/p' /etc/systemd/system/nexfiber-api.service 2>/dev/null | head -n 1)"
BIND_HOST="${BIND_HOST:-127.0.0.1}"
HTTP_CODE="000"
for _ in $(seq 1 30); do
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 8 "http://${BIND_HOST}:${APP_PORT}/healthz" 2>/dev/null || echo "000")
    [ "$HTTP_CODE" = "200" ] && break
    sleep 2
done
if [ "$HTTP_CODE" = "200" ]; then
    trap - ERR HUP INT TERM
    echo -e "${GREEN}✔ Update selesai, API OK (HTTP ${HTTP_CODE})${NC}"
else
    echo -e "${RED}⚠ API tidak sehat setelah update (HTTP ${HTTP_CODE}) — rollback kode lama...${NC}"
    run_step rsync -a --delete --exclude 'venv/' --exclude 'node_modules/' --exclude 'dist/' --exclude '__pycache__/' \
        "$APP_BACKUP/" "$APP_DIR/"
    run_step chown -R "$APP_SYSTEM_USER:$APP_SYSTEM_USER" "$APP_DIR"
    systemctl restart nexfiber-api nexfiber-worker 2>/dev/null || true
    echo -e "${RED}Kode lama di-restore dari ${APP_BACKUP}. DB TIDAK di-rollback otomatis; restore DB dari ${DB_DUMP} bila migrasi sudah jalan.${NC}"
    exit 1
fi

# Retensi backup: sisakan 5 set terbaru (dump DB, salinan aplikasi, config)
# agar /var/backups/nexfiber tidak menumpuk tanpa batas. Insiden disk penuh
# 2026-12-03: 106 dump menumpuk sampai 25 GB dan PostgreSQL PANIC. Blok ini
# hanya tercapai sesudah health check lulus (kegagalan keluar lebih dulu),
# jadi backup rollback putaran ini tidak pernah ikut terhapus.
KEEP_BACKUPS=5
ls -t "$BACKUP_DIR"/db-*.sql 2>/dev/null | tail -n +$((KEEP_BACKUPS+1)) | xargs -r rm -f || true
ls -dt "$BACKUP_DIR"/app-* 2>/dev/null | tail -n +$((KEEP_BACKUPS+1)) | xargs -r rm -rf || true
ls -t "$BACKUP_DIR"/config.ini.* 2>/dev/null | tail -n +$((KEEP_BACKUPS+1)) | xargs -r rm -f || true
echo -e "${CYAN}Retensi backup: menyisakan ${KEEP_BACKUPS} set terbaru di ${BACKUP_DIR}.${NC}"
