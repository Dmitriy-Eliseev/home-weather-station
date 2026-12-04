/*
 * Program:   weather-base
 * File:      weather_base.c
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * weather-base - сервер синхронизации базы погодной станции (порт 8753).
 *
 * Отдаёт мобильному приложению данные из SQLite-базы станции по простому
 * протоколу поверх HTTP/1.1 (см. PROTOCOL.md):
 *   GET /v1/info    - сведения о базе (число записей, последний ID, ...)
 *   GET /v1/rows    - записи с ID > after (только новые) или диапазон ID
 *   GET /v1/digest  - контрольные суммы блоков по 1024 ID (поиск изменённых записей)
 *   GET /healthz    - "ok"
 *
 * Особенности:
 *  - база открывается строго на чтение, временные данные SQLite - в памяти,
 *    программа ничего не пишет на накопитель (временных файлов нет вообще);
 *  - один поток, poll(), неблокирующие сокеты: ресурсов почти не требует;
 *  - короткие читающие транзакции (данные копируются в память до отправки
 *    клиенту), поэтому медленный клиент не может задержать запись станции;
 *  - systemd: Type=notify и watchdog (WATCHDOG=1 шлёт сам рабочий цикл, так что
 *    зависание программы или обращения к накопителю приводит к перезапуску).
 *
 * Зависимость: только libsqlite3.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <getopt.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>
#include <unistd.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <sys/un.h>
#include <sqlite3.h>

#define VERSION           "1.0.0"
#define PROTO_VERSION     1
#define DEFAULT_DB        "/weather_fs/weather_data.db"
#define DEFAULT_PORT      8753
#define DEFAULT_RESCAN    3600      /* полная перепроверка базы не чаще, с */

#define CHUNK_SIZE        1024      /* ID в одном блоке контрольных сумм */
#define MAX_CHUNKS        (1 << 20)
#define REC_SIZE          65        /* размер записи в двоичном формате */
#define ROWS_DEF_LIMIT    20000
#define ROWS_MAX_LIMIT    50000
#define SCAN_BATCH        20000     /* строк на одну читающую транзакцию при сканировании */

#define MAX_CONNS         32
#define REQ_MAX           4096
#define IDLE_TIMEOUT      15        /* с без запроса от клиента */
#define WRITE_TIMEOUT     30        /* с без прогресса при отправке ответа */
#define MIN_FULL_INTERVAL 30        /* не чаще одной принудительной полной проверки, с */
#define STABLE_AGE        2         /* файл БД менялся раньше, чем N с назад - кэшу можно верить */
#define MAX_PATH_LEN      1024

#define TABLE_SQL  "\"Sensors data\""
#define COLS_SQL   "\"ID\",\"Timestamp\",\"DS18B20_temp\",\"BMP280_press\"," \
                   "\"HTU21D_hum\",\"BMP280_temp\",\"HTU21D_temp\",\"BMP280_HTU21D_avg_temp\""

/* ------------------------------------------------------------------------ */
/* Настройки и журнал                                                        */
/* ------------------------------------------------------------------------ */

static struct {
    const char *db_path;
    const char *bind_addr;
    int         port;
    const char *pressure_unit;
    int         rescan;
    int         verbose;
} cfg = { DEFAULT_DB, "0.0.0.0", DEFAULT_PORT, "mmhg", DEFAULT_RESCAN, 0 };

static volatile sig_atomic_t g_stop = 0;

static long mono_sec(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long)ts.tv_sec;
}

/* Сообщения об ошибках - в stderr (journald), но не чаще раза в минуту на ключ:
 * при затяжной проблеме журнал не раздувается и накопитель не изнашивается. */
enum { LOG_DB, LOG_NET, LOG_REQ, LOG_KEYS };

static void log_throttled(int key, const char *fmt, ...)
{
    static long last[LOG_KEYS];
    static int  used[LOG_KEYS];
    long now = mono_sec();
    if (used[key] && now - last[key] < 60)
        return;
    used[key] = 1;
    last[key] = now;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

#define VLOG(...) do { if (cfg.verbose) { fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

/* ------------------------------------------------------------------------ */
/* systemd: уведомления и watchdog                                           */
/* ------------------------------------------------------------------------ */

static long long wd_usec = 0;
static struct timespec wd_last;

static void sd_notify_str(const char *msg)
{
    const char *addr = getenv("NOTIFY_SOCKET");
    if (!addr || !*addr)
        return;
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof sa);
    sa.sun_family = AF_UNIX;
    size_t l = strlen(addr);
    if (l >= sizeof sa.sun_path)
        return;
    memcpy(sa.sun_path, addr, l);
    socklen_t sl = (socklen_t)(offsetof(struct sockaddr_un, sun_path) + l);
    if (addr[0] == '@')
        sa.sun_path[0] = '\0';          /* абстрактный сокет: без завершающего нуля */
    else
        sl++;
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return;
    (void)sendto(fd, msg, strlen(msg), MSG_NOSIGNAL, (struct sockaddr *)&sa, sl);
    close(fd);
}

static void wd_init(void)
{
    const char *e = getenv("WATCHDOG_USEC");
    const char *p = getenv("WATCHDOG_PID");
    if (!e)
        return;
    if (p && (pid_t)atol(p) != getpid())
        return;
    wd_usec = atoll(e);
    memset(&wd_last, 0, sizeof wd_last);
}

/* Вызывается из рабочего цикла и из длинных операций с БД. */
static void wd_tick(void)
{
    if (wd_usec <= 0)
        return;
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    long long el = ((long long)now.tv_sec - wd_last.tv_sec) * 1000000LL +
                   ((long long)now.tv_nsec - wd_last.tv_nsec) / 1000LL;
    if (el >= wd_usec / 3) {
        sd_notify_str("WATCHDOG=1");
        wd_last = now;
    }
}

/* ------------------------------------------------------------------------ */
/* CRC-32 (тот же, что java.util.zip.CRC32 / zlib)                           */
/* ------------------------------------------------------------------------ */

static uint32_t crc_table[256];

static void crc_init(void)
{
    for (uint32_t n = 0; n < 256; n++) {
        uint32_t c = n;
        for (int k = 0; k < 8; k++)
            c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
        crc_table[n] = c;
    }
}

static uint32_t crc32_update(uint32_t crc, const uint8_t *p, size_t n)
{
    uint32_t c = crc ^ 0xFFFFFFFFu;
    while (n--)
        c = crc_table[(c ^ *p++) & 0xFF] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

/* ------------------------------------------------------------------------ */
/* Динамический буфер                                                        */
/* ------------------------------------------------------------------------ */

typedef struct { uint8_t *p; size_t len, cap; } buf_t;

static int buf_reserve(buf_t *b, size_t extra)
{
    if (b->len + extra <= b->cap)
        return 0;
    size_t nc = b->cap ? b->cap : 4096;
    while (nc < b->len + extra)
        nc *= 2;
    uint8_t *np = realloc(b->p, nc);
    if (!np)
        return -1;
    b->p = np;
    b->cap = nc;
    return 0;
}

static uint8_t *buf_grow(buf_t *b, size_t n)   /* добавить n байт, вернуть указатель на них */
{
    if (buf_reserve(b, n))
        return NULL;
    uint8_t *r = b->p + b->len;
    b->len += n;
    return r;
}

static int buf_printf(buf_t *b, const char *fmt, ...)
{
    va_list ap, ap2;
    va_start(ap, fmt);
    va_copy(ap2, ap);
    int n = vsnprintf(NULL, 0, fmt, ap);
    va_end(ap);
    if (n < 0 || buf_reserve(b, (size_t)n + 1)) {
        va_end(ap2);
        return -1;
    }
    vsnprintf((char *)b->p + b->len, (size_t)n + 1, fmt, ap2);
    va_end(ap2);
    b->len += (size_t)n;
    return 0;
}

static void put_le32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static void put_le64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (8 * i)); }

/* ------------------------------------------------------------------------ */
/* База данных                                                               */
/* ------------------------------------------------------------------------ */

static sqlite3 *db_open(void)
{
    sqlite3 *db = NULL;
    int rc = sqlite3_open_v2(cfg.db_path, &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_NOMUTEX, NULL);
    if (rc != SQLITE_OK) {
        log_throttled(LOG_DB, "weather-base: не удалось открыть базу %s: %s",
                      cfg.db_path, db ? sqlite3_errmsg(db) : "нет памяти");
        sqlite3_close(db);
        return NULL;
    }
    sqlite3_busy_timeout(db, 3000);
    sqlite3_exec(db, "PRAGMA query_only=ON; PRAGMA temp_store=MEMORY; PRAGMA cache_size=-2048;",
                 NULL, NULL, NULL);
    return db;
}

/*
 * Запись в двоичном формате (REC_SIZE = 65 байт, little-endian):
 *   [0]      маска NULL: бит i (0..5) - i-е вещественное поле NULL, бит 6 - Timestamp NULL
 *   [1..8]   ID          int64
 *   [9..16]  Timestamp   int64
 *   [17..64] шесть double (IEEE 754): DS18B20_temp, BMP280_press, HTU21D_hum,
 *            BMP280_temp, HTU21D_temp, BMP280_HTU21D_avg_temp (NULL -> 0.0)
 */
static void pack_row(uint8_t out[REC_SIZE], sqlite3_stmt *st)
{
    uint8_t mask = 0;
    put_le64(out + 1, (uint64_t)sqlite3_column_int64(st, 0));
    if (sqlite3_column_type(st, 1) == SQLITE_NULL) {
        mask |= 0x40;
        put_le64(out + 9, 0);
    } else {
        put_le64(out + 9, (uint64_t)sqlite3_column_int64(st, 1));
    }
    for (int i = 0; i < 6; i++) {
        double d = 0.0;
        if (sqlite3_column_type(st, 2 + i) == SQLITE_NULL)
            mask |= (uint8_t)(1u << i);
        else
            d = sqlite3_column_double(st, 2 + i);
        uint64_t bits;
        memcpy(&bits, &d, sizeof bits);
        put_le64(out + 17 + 8 * i, bits);
    }
    out[0] = mask;
}

static int tsv_row(buf_t *b, sqlite3_stmt *st)
{
    if (buf_printf(b, "%lld\t", (long long)sqlite3_column_int64(st, 0)))
        return -1;
    if (sqlite3_column_type(st, 1) != SQLITE_NULL &&
        buf_printf(b, "%lld", (long long)sqlite3_column_int64(st, 1)))
        return -1;
    for (int i = 0; i < 6; i++) {
        if (buf_printf(b, "\t"))
            return -1;
        if (sqlite3_column_type(st, 2 + i) != SQLITE_NULL &&
            buf_printf(b, "%.17g", sqlite3_column_double(st, 2 + i)))
            return -1;
    }
    return buf_printf(b, "\n");
}

static int q_int64(sqlite3 *db, const char *sql, int64_t *out)
{
    sqlite3_stmt *st = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &st, NULL) != SQLITE_OK)
        return -1;
    int rc = sqlite3_step(st);
    if (rc == SQLITE_ROW)
        *out = sqlite3_column_type(st, 0) == SQLITE_NULL ? 0 : sqlite3_column_int64(st, 0);
    else if (rc == SQLITE_DONE)
        *out = 0;
    sqlite3_finalize(st);
    return (rc == SQLITE_ROW || rc == SQLITE_DONE) ? 0 : -1;
}

/* --- «штамп» файлов базы: по нему узнаём, что база не менялась --------------- */

struct fstamp { int ok; ino_t ino; off_t size; time_t sec; long nsec; };
struct stamp  { struct fstamp db, wal; };

static void fstamp_take(struct fstamp *f, const char *path)
{
    struct stat sb;
    if (stat(path, &sb) != 0) {
        memset(f, 0, sizeof *f);
        return;
    }
    f->ok = 1;
    f->ino = sb.st_ino;
    f->size = sb.st_size;
    f->sec = sb.st_mtim.tv_sec;
    f->nsec = sb.st_mtim.tv_nsec;
}

static void stamp_take(struct stamp *s)
{
    char wal[MAX_PATH_LEN + 8];
    fstamp_take(&s->db, cfg.db_path);
    snprintf(wal, sizeof wal, "%s-wal", cfg.db_path);
    fstamp_take(&s->wal, wal);
}

static int fstamp_eq(const struct fstamp *a, const struct fstamp *b)
{
    return a->ok == b->ok && a->ino == b->ino && a->size == b->size &&
           a->sec == b->sec && a->nsec == b->nsec;
}

static int stamp_eq(const struct stamp *a, const struct stamp *b)
{
    return fstamp_eq(&a->db, &b->db) && fstamp_eq(&a->wal, &b->wal);
}

/* Штамп «устоялся»: файл менялся давно, и совпадение штампов означает неизменность
 * (mtime имеет конечную точность, поэтому свежим изменениям не доверяем). */
static int stamp_stable(const struct stamp *s)
{
    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    time_t newest = s->db.sec > s->wal.sec ? s->db.sec : s->wal.sec;
    return now.tv_sec - newest >= STABLE_AGE;
}

/* --- /v1/info -------------------------------------------------------------- */

static struct {
    int valid, stable;
    struct stamp st;
    int64_t rows, min_id, max_id, max_ts;
} info_cache;

static int info_refresh(void)
{
    struct stamp cur;
    stamp_take(&cur);
    if (info_cache.valid && info_cache.stable && stamp_eq(&cur, &info_cache.st))
        return 0;
    sqlite3 *db = db_open();
    if (!db)
        return -1;
    int64_t rows, mn, mx, mts;
    int bad = q_int64(db, "SELECT COUNT(*) FROM " TABLE_SQL " WHERE \"ID\">0", &rows) ||
              q_int64(db, "SELECT MIN(\"ID\") FROM " TABLE_SQL " WHERE \"ID\">0", &mn) ||
              q_int64(db, "SELECT MAX(\"ID\") FROM " TABLE_SQL, &mx) ||
              q_int64(db, "SELECT MAX(\"Timestamp\") FROM " TABLE_SQL, &mts);
    if (bad)
        log_throttled(LOG_DB, "weather-base: ошибка чтения базы: %s", sqlite3_errmsg(db));
    sqlite3_close(db);
    if (bad) {
        info_cache.valid = 0;
        return -1;
    }
    info_cache.valid = 1;
    info_cache.stable = stamp_stable(&cur);
    info_cache.st = cur;
    info_cache.rows = rows;
    info_cache.min_id = mn;
    info_cache.max_id = mx;
    info_cache.max_ts = mts;
    return 0;
}

/* --- /v1/digest: CRC32 по блокам ID --------------------------------------- */
/*
 * Блок k содержит записи с ID от k*1024+1 до (k+1)*1024. Его контрольная сумма -
 * CRC32 от подряд идущих двоичных записей (pack_row) по возрастанию ID.
 * Пустой блок имеет сумму 0.
 *
 * Обычно база только дополняется, поэтому после изменения файла перечитывается
 * лишь последний блок и новые. Полное сканирование (чтобы заметить правки старых
 * записей) выполняется при первом обращении, не чаще раза в `rescan` секунд и по
 * запросу клиента (?verify=1, не чаще раза в MIN_FULL_INTERVAL секунд).
 */

static struct {
    int valid, stable;
    uint32_t *crc;
    size_t n, cap;
    int64_t max_id;
    struct stamp st, st_full;
    long last_full;          /* mono_sec() последнего полного сканирования */
} dg;

static int dg_set(size_t i, uint32_t v)
{
    if (i >= dg.cap) {
        size_t nc = dg.cap ? dg.cap * 2 : 256;
        while (nc <= i)
            nc *= 2;
        uint32_t *p = realloc(dg.crc, nc * sizeof *p);
        if (!p)
            return -1;
        dg.crc = p;
        dg.cap = nc;
    }
    dg.crc[i] = v;
    return 0;
}

static int digest_scan(sqlite3 *db, size_t c0)
{
    sqlite3_stmt *st = NULL;
    if (sqlite3_prepare_v2(db,
            "SELECT " COLS_SQL " FROM " TABLE_SQL " WHERE \"ID\">?1 ORDER BY \"ID\" LIMIT ?2",
            -1, &st, NULL) != SQLITE_OK)
        return -1;

    int64_t last = (int64_t)c0 * CHUNK_SIZE;   /* строки с ID > last */
    int64_t cur = -1;
    size_t n = c0;
    uint32_t crc = 0;
    int err = 0;

    for (;;) {
        int rows = 0, rc;
        sqlite3_reset(st);
        sqlite3_bind_int64(st, 1, last);
        sqlite3_bind_int(st, 2, SCAN_BATCH);
        while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
            uint8_t rec[REC_SIZE];
            int64_t id = sqlite3_column_int64(st, 0);
            int64_t c = (id - 1) / CHUNK_SIZE;
            if (c >= MAX_CHUNKS) { err = 1; break; }
            pack_row(rec, st);
            if (c != cur) {
                if (cur >= 0) {
                    if (dg_set((size_t)cur, crc)) { err = 1; break; }
                    n = (size_t)cur + 1;
                }
                while ((int64_t)n < c) {
                    if (dg_set(n, 0)) { err = 1; break; }
                    n++;
                }
                if (err) break;
                cur = c;
                crc = 0;
            }
            crc = crc32_update(crc, rec, REC_SIZE);
            last = id;
            rows++;
        }
        if (err || (rc != SQLITE_DONE && rc != SQLITE_ROW)) {
            err = 1;
            break;
        }
        wd_tick();
        if (rows < SCAN_BATCH)
            break;
    }
    sqlite3_finalize(st);
    if (err)
        return -1;
    if (cur >= 0) {
        if (dg_set((size_t)cur, crc))
            return -1;
        n = (size_t)cur + 1;
    }
    dg.n = n;
    dg.max_id = last;
    return 0;
}

static int digest_refresh(int force)
{
    struct stamp cur;
    stamp_take(&cur);
    long now = mono_sec();
    int full = 0;

    if (!dg.valid) {
        full = 1;
    } else if (!cur.db.ok || cur.db.ino != dg.st.db.ino || cur.db.size < dg.st.db.size) {
        full = 1;                                 /* файл подменён или уменьшился */
    } else if (!stamp_eq(&cur, &dg.st_full)) {
        if (force && now - dg.last_full >= MIN_FULL_INTERVAL)
            full = 1;
        else if (now - dg.last_full >= cfg.rescan)
            full = 1;
    }
    if (!full && dg.valid && dg.stable && stamp_eq(&cur, &dg.st))
        return 0;

    sqlite3 *db = db_open();
    if (!db)
        return -1;
    int rc;
    size_t c0 = 0;
    if (!full && dg.max_id > 0)
        c0 = (size_t)((dg.max_id - 1) / CHUNK_SIZE);
    rc = digest_scan(db, c0);
    if (rc)
        log_throttled(LOG_DB, "weather-base: ошибка сканирования базы: %s", sqlite3_errmsg(db));
    sqlite3_close(db);
    if (rc) {
        dg.valid = 0;
        return -1;
    }
    dg.valid = 1;
    dg.st = cur;
    dg.stable = stamp_stable(&cur);
    if (full || c0 == 0) {
        dg.st_full = cur;
        dg.last_full = now;
    }
    return 0;
}

/* ------------------------------------------------------------------------ */
/* HTTP-соединения                                                           */
/* ------------------------------------------------------------------------ */

struct conn {
    int      fd;
    long     last;                  /* mono_sec() последней активности */
    char     rbuf[REQ_MAX];
    size_t   rlen;
    int      has_resp;
    uint8_t *body;
    size_t   body_len, sent, hdr_len;
    char     hdr[640];
    char     extra[128];            /* дополнительные заголовки ответа */
    int      keep, head_only;
};

static struct conn conns[MAX_CONNS];

static const char *status_text(int s)
{
    switch (s) {
    case 200: return "OK";
    case 400: return "Bad Request";
    case 404: return "Not Found";
    case 405: return "Method Not Allowed";
    case 431: return "Request Header Fields Too Large";
    case 503: return "Service Unavailable";
    default:  return "Internal Server Error";
    }
}

/* body - выделенный malloc буфер (владение переходит соединению) или NULL */
static void respond(struct conn *c, int status, const char *ctype, uint8_t *body, size_t len)
{
    c->hdr_len = (size_t)snprintf(c->hdr, sizeof c->hdr,
        "HTTP/1.1 %d %s\r\n"
        "Server: weather-base/" VERSION "\r\n"
        "Content-Type: %s\r\n"
        "Content-Length: %zu\r\n"
        "Cache-Control: no-store\r\n"
        "%s"
        "Connection: %s\r\n\r\n",
        status, status_text(status), ctype, len, c->extra, c->keep ? "keep-alive" : "close");
    c->extra[0] = '\0';
    c->body = body;
    c->body_len = len;
    c->sent = 0;
    c->has_resp = 1;
}

static void respond_err(struct conn *c, int status, const char *msg)
{
    char tmp[160];
    int n = snprintf(tmp, sizeof tmp, "{\"error\":\"%s\"}", msg);
    uint8_t *b = malloc((size_t)n);
    if (b)
        memcpy(b, tmp, (size_t)n);
    respond(c, status, "application/json", b, b ? (size_t)n : 0);
}

/* --- разбор запроса --------------------------------------------------------- */

static int qget(const char *q, const char *key, char *out, size_t outsz)
{
    size_t kl = strlen(key);
    while (q && *q) {
        if (strncmp(q, key, kl) == 0 && q[kl] == '=') {
            const char *v = q + kl + 1;
            size_t n = strcspn(v, "&");
            if (n >= outsz)
                n = outsz - 1;
            memcpy(out, v, n);
            out[n] = '\0';
            return 1;
        }
        const char *amp = strchr(q, '&');
        q = amp ? amp + 1 : NULL;
    }
    return 0;
}

/* 0 - ok (значение или default), -1 - некорректное число */
static int qint(const char *q, const char *key, int64_t def, int64_t *out)
{
    char v[32];
    if (!qget(q, key, v, sizeof v)) {
        *out = def;
        return 0;
    }
    char *e;
    errno = 0;
    long long x = strtoll(v, &e, 10);
    if (e == v || *e || errno)
        return -1;
    *out = x;
    return 0;
}

static int qflag(const char *q, const char *key)
{
    char v[8];
    return qget(q, key, v, sizeof v) && (v[0] == '1' || strcasecmp(v, "true") == 0);
}

/* --- обработчики ------------------------------------------------------------- */

static void h_info(struct conn *c)
{
    if (info_refresh()) {
        respond_err(c, 503, "database unavailable");
        return;
    }
    char tmp[512];
    int n = snprintf(tmp, sizeof tmp,
        "{\"proto\":%d,\"server\":\"weather-base " VERSION "\",\"time\":%lld,"
        "\"rows\":%lld,\"min_id\":%lld,\"max_id\":%lld,\"max_ts\":%lld,"
        "\"chunk\":%d,\"pressure_unit\":\"%s\"}",
        PROTO_VERSION, (long long)time(NULL),
        (long long)info_cache.rows, (long long)info_cache.min_id,
        (long long)info_cache.max_id, (long long)info_cache.max_ts,
        CHUNK_SIZE, cfg.pressure_unit);
    uint8_t *b = malloc((size_t)n);
    if (!b) { respond_err(c, 500, "out of memory"); return; }
    memcpy(b, tmp, (size_t)n);
    respond(c, 200, "application/json", b, (size_t)n);
}

static void h_digest(struct conn *c, const char *q)
{
    if (digest_refresh(qflag(q, "verify"))) {
        respond_err(c, 503, "database unavailable");
        return;
    }
    buf_t b = {0};
    long age = mono_sec() - dg.last_full;
    int ok = buf_printf(&b, "{\"chunk\":%d,\"count\":%zu,\"scan_age\":%ld,\"crc\":[",
                        CHUNK_SIZE, dg.n, age) == 0;
    for (size_t i = 0; ok && i < dg.n; i++)
        ok = buf_printf(&b, i ? ",%u" : "%u", (unsigned)dg.crc[i]) == 0;
    ok = ok && buf_printf(&b, "]}") == 0;
    if (!ok) {
        free(b.p);
        respond_err(c, 500, "out of memory");
        return;
    }
    respond(c, 200, "application/json", b.p, b.len);
}

static void h_rows(struct conn *c, const char *q)
{
    int64_t after, upto, limit;
    char fmt[8] = "bin";
    if (qint(q, "after", 0, &after) || qint(q, "upto", INT64_MAX, &upto) ||
        qint(q, "limit", ROWS_DEF_LIMIT, &limit)) {
        respond_err(c, 400, "bad number in query");
        return;
    }
    qget(q, "fmt", fmt, sizeof fmt);
    int tsv = strcmp(fmt, "tsv") == 0;
    if (!tsv && strcmp(fmt, "bin") != 0) {
        respond_err(c, 400, "bad fmt");
        return;
    }
    if (after < 0) after = 0;
    if (limit < 1) limit = 1;
    if (limit > ROWS_MAX_LIMIT) limit = ROWS_MAX_LIMIT;

    sqlite3 *db = db_open();
    if (!db) { respond_err(c, 503, "database unavailable"); return; }
    sqlite3_stmt *st = NULL;
    if (sqlite3_prepare_v2(db,
            "SELECT " COLS_SQL " FROM " TABLE_SQL
            " WHERE \"ID\">?1 AND \"ID\"<=?2 ORDER BY \"ID\" LIMIT ?3",
            -1, &st, NULL) != SQLITE_OK) {
        log_throttled(LOG_DB, "weather-base: %s", sqlite3_errmsg(db));
        sqlite3_close(db);
        respond_err(c, 503, "database unavailable");
        return;
    }
    sqlite3_bind_int64(st, 1, after);
    sqlite3_bind_int64(st, 2, upto);
    sqlite3_bind_int64(st, 3, limit + 1);       /* лишняя строка - признак «есть ещё» */

    buf_t b = {0};
    int mem_ok = 1;
    if (tsv)
        mem_ok = buf_printf(&b, "ID\tTimestamp\tDS18B20_temp\tBMP280_press\tHTU21D_hum\t"
                                "BMP280_temp\tHTU21D_temp\tBMP280_HTU21D_avg_temp\n") == 0;
    else
        mem_ok = buf_grow(&b, 12) != NULL;           /* заголовок заполним в конце */
    int count = 0, more = 0, rc = SQLITE_DONE;
    while (mem_ok && (rc = sqlite3_step(st)) == SQLITE_ROW) {
        if (count == limit) { more = 1; break; }
        if (tsv) {
            mem_ok = tsv_row(&b, st) == 0;
        } else {
            uint8_t *r = buf_grow(&b, REC_SIZE);
            if (!r) { mem_ok = 0; break; }
            pack_row(r, st);
        }
        count++;
    }
    int db_ok = mem_ok ? (rc == SQLITE_DONE || rc == SQLITE_ROW) : 1;
    if (!mem_ok || !db_ok)
        log_throttled(LOG_DB, "weather-base: ошибка выборки: %s", mem_ok ? sqlite3_errmsg(db) : "нет памяти");
    sqlite3_finalize(st);
    sqlite3_close(db);                               /* читающая транзакция закрыта до отправки */
    if (!mem_ok || !db_ok) {
        free(b.p);
        respond_err(c, mem_ok ? 503 : 500, mem_ok ? "database error" : "out of memory");
        return;
    }
    if (!tsv) {
        memcpy(b.p, "WBR1", 4);
        put_le32(b.p + 4, (uint32_t)count);
        put_le32(b.p + 8, more ? 1u : 0u);
        uint32_t crc = crc32_update(0, b.p + 12, (size_t)count * REC_SIZE);
        uint8_t *t = buf_grow(&b, 4);
        if (!t) { free(b.p); respond_err(c, 500, "out of memory"); return; }
        put_le32(t, crc);
    }
    snprintf(c->extra, sizeof c->extra, "X-Rows: %d\r\nX-More: %d\r\n", count, more);
    respond(c, 200, tsv ? "text/tab-separated-values; charset=utf-8" : "application/octet-stream",
            b.p, b.len);
}

static void handle_request(struct conn *c, const char *method, const char *target)
{
    char path[128], query[256] = "";
    const char *qm = strchr(target, '?');
    size_t pl = qm ? (size_t)(qm - target) : strlen(target);
    if (pl >= sizeof path) {
        respond_err(c, 404, "not found");
        return;
    }
    memcpy(path, target, pl);
    path[pl] = '\0';
    if (qm) {
        strncpy(query, qm + 1, sizeof query - 1);
        query[sizeof query - 1] = '\0';
    }
    if (strcmp(method, "GET") != 0 && strcmp(method, "HEAD") != 0) {
        respond_err(c, 405, "method not allowed");
        return;
    }
    c->head_only = strcmp(method, "HEAD") == 0;
    VLOG("%s %s", method, target);

    if (strcmp(path, "/v1/info") == 0)
        h_info(c);
    else if (strcmp(path, "/v1/rows") == 0)
        h_rows(c, query);
    else if (strcmp(path, "/v1/digest") == 0)
        h_digest(c, query);
    else if (strcmp(path, "/healthz") == 0) {
        uint8_t *b = malloc(3);
        if (b) memcpy(b, "ok\n", 3);
        respond(c, 200, "text/plain", b, b ? 3 : 0);
    } else if (strcmp(path, "/") == 0) {
        static const char banner[] = "weather-base " VERSION "\n";
        uint8_t *b = malloc(sizeof banner - 1);
        if (b) memcpy(b, banner, sizeof banner - 1);
        respond(c, 200, "text/plain", b, b ? sizeof banner - 1 : 0);
    } else {
        respond_err(c, 404, "not found");
    }
}

/* true, если в заголовках есть Connection: <token> */
static int hdr_conn_has(const char *hdrs, const char *token)
{
    const char *p = hdrs;
    while ((p = strcasestr(p, "\r\nconnection:")) != NULL) {
        p += 13;
        size_t eol = strcspn(p, "\r");
        char line[64];
        if (eol >= sizeof line) eol = sizeof line - 1;
        memcpy(line, p, eol);
        line[eol] = '\0';
        if (strcasestr(line, token))
            return 1;
    }
    return 0;
}

static void conn_close(struct conn *c)
{
    if (c->fd >= 0)
        close(c->fd);
    free(c->body);
    memset(c, 0, sizeof *c);
    c->fd = -1;
}

/* Отправляет ответ. 1 - готово, 0 - ждать POLLOUT, -1 - ошибка. */
static int conn_flush(struct conn *c)
{
    while (c->sent < c->hdr_len + (c->head_only ? 0 : c->body_len)) {
        struct iovec iov[2];
        int n = 0;
        if (c->sent < c->hdr_len) {
            iov[n].iov_base = c->hdr + c->sent;
            iov[n].iov_len = c->hdr_len - c->sent;
            n++;
        }
        if (!c->head_only && c->body_len) {
            size_t off = c->sent > c->hdr_len ? c->sent - c->hdr_len : 0;
            iov[n].iov_base = c->body + off;
            iov[n].iov_len = c->body_len - off;
            n++;
        }
        ssize_t w = writev(c->fd, iov, n);
        if (w < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK)
                return 0;
            if (errno == EINTR)
                continue;
            return -1;
        }
        c->sent += (size_t)w;
        c->last = mono_sec();
    }
    return 1;
}

/* Обрабатывает накопленные данные: разбирает запросы и отправляет ответы.
 * Возвращает 0, если соединение остаётся, -1, если его нужно закрыть. */
static int conn_progress(struct conn *c)
{
    for (;;) {
        if (c->has_resp) {
            int r = conn_flush(c);
            if (r < 0)
                return -1;
            if (r == 0)
                return 0;
            free(c->body);
            c->body = NULL;
            c->has_resp = 0;
            c->head_only = 0;
            if (!c->keep)
                return -1;
        }
        c->rbuf[c->rlen] = '\0';
        char *end = strstr(c->rbuf, "\r\n\r\n");
        if (!end) {
            if (c->rlen >= REQ_MAX - 1) {
                c->keep = 0;
                respond_err(c, 431, "request too large");
                continue;
            }
            return 0;
        }
        size_t req_len = (size_t)(end - c->rbuf) + 4;
        char method[8], target[512], version[16];
        char saved = c->rbuf[req_len];
        c->rbuf[req_len] = '\0';        /* заголовки ищем только в этом запросе, не в следующих */
        c->keep = 1;
        if (sscanf(c->rbuf, "%7s %511s %15s", method, target, version) != 3 ||
            strncmp(version, "HTTP/1.", 7) != 0) {
            c->keep = 0;
            respond_err(c, 400, "bad request");
        } else {
            if (strcmp(version, "HTTP/1.0") == 0)
                c->keep = hdr_conn_has(c->rbuf, "keep-alive");
            else if (hdr_conn_has(c->rbuf, "close"))
                c->keep = 0;
            handle_request(c, method, target);
        }
        c->rbuf[req_len] = saved;
        memmove(c->rbuf, c->rbuf + req_len, c->rlen - req_len);
        c->rlen -= req_len;
    }
}

/* ------------------------------------------------------------------------ */
/* Сервер                                                                    */
/* ------------------------------------------------------------------------ */

static void on_signal(int sig) { (void)sig; g_stop = 1; }

static int listen_socket(void)
{
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) {
        perror("socket");
        return -1;
    }
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)cfg.port);
    if (inet_pton(AF_INET, cfg.bind_addr, &sa.sin_addr) != 1) {
        fprintf(stderr, "weather-base: некорректный адрес привязки: %s\n", cfg.bind_addr);
        close(fd);
        return -1;
    }
    if (bind(fd, (struct sockaddr *)&sa, sizeof sa) < 0 || listen(fd, 16) < 0) {
        fprintf(stderr, "weather-base: %s:%d: %s\n", cfg.bind_addr, cfg.port, strerror(errno));
        close(fd);
        return -1;
    }
    return fd;
}

static void serve(int lfd)
{
    struct pollfd pfds[MAX_CONNS + 1];
    int owner[MAX_CONNS + 1];

    while (!g_stop) {
        int np = 0;
        pfds[np].fd = lfd;
        pfds[np].events = POLLIN;
        owner[np++] = -1;
        for (int i = 0; i < MAX_CONNS; i++) {
            if (conns[i].fd < 0)
                continue;
            pfds[np].fd = conns[i].fd;
            pfds[np].events = conns[i].has_resp ? POLLOUT : POLLIN;
            owner[np++] = i;
        }
        int r = poll(pfds, (nfds_t)np, 1000);
        wd_tick();
        if (g_stop)
            break;
        if (r < 0) {
            if (errno != EINTR)
                log_throttled(LOG_NET, "weather-base: poll: %s", strerror(errno));
            continue;
        }
        long now = mono_sec();

        if (pfds[0].revents & POLLIN) {
            for (;;) {
                int fd = accept4(lfd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
                if (fd < 0)
                    break;
                int slot = -1;
                for (int i = 0; i < MAX_CONNS; i++)
                    if (conns[i].fd < 0) { slot = i; break; }
                if (slot < 0) {
                    close(fd);                  /* слишком много соединений */
                    continue;
                }
                conns[slot].fd = fd;
                conns[slot].last = now;
            }
        }
        for (int k = 1; k < np; k++) {
            struct conn *c = &conns[owner[k]];
            short ev = pfds[k].revents;
            if (!ev)
                continue;
            int drop = 0;
            if (ev & (POLLERR | POLLNVAL)) {
                drop = 1;
            } else if (!c->has_resp && (ev & (POLLIN | POLLHUP))) {
                ssize_t n = recv(c->fd, c->rbuf + c->rlen, sizeof c->rbuf - 1 - c->rlen, 0);
                if (n == 0)
                    drop = 1;
                else if (n < 0)
                    drop = !(errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR);
                else {
                    c->rlen += (size_t)n;
                    c->last = now;
                    drop = conn_progress(c) < 0;
                }
            } else if (c->has_resp && (ev & (POLLOUT | POLLHUP))) {
                drop = conn_progress(c) < 0;
            }
            if (drop)
                conn_close(c);
        }
        now = mono_sec();
        for (int i = 0; i < MAX_CONNS; i++) {
            if (conns[i].fd < 0)
                continue;
            long lim = conns[i].has_resp ? WRITE_TIMEOUT : IDLE_TIMEOUT;
            if (now - conns[i].last > lim)
                conn_close(&conns[i]);
        }
    }
}

static void usage(const char *prog)
{
    printf("weather-base " VERSION " - сервер синхронизации базы погодной станции\n\n"
           "Использование: %s [параметры]\n"
           "  -d ФАЙЛ   база SQLite            (WEATHER_DB, по умолчанию " DEFAULT_DB ")\n"
           "  -p ПОРТ   порт                   (WEATHER_BASE_PORT, по умолчанию 8753)\n"
           "  -b АДРЕС  адрес привязки         (WEATHER_BASE_BIND, по умолчанию 0.0.0.0)\n"
           "  -u ЕД     единицы давления в базе, сообщается клиентам: mmhg|hpa|pa|auto\n"
           "                                   (WEATHER_PRESSURE_UNIT, по умолчанию mmhg)\n"
           "  -r СЕК    период полной перепроверки базы (WEATHER_BASE_RESCAN, 3600)\n"
           "  -v        подробный журнал\n"
           "  -V        версия\n", prog);
}

int main(int argc, char **argv)
{
    const char *e;
    if ((e = getenv("WEATHER_DB")) && *e) cfg.db_path = e;
    if ((e = getenv("WEATHER_BASE_PORT")) && *e) cfg.port = atoi(e);
    if ((e = getenv("WEATHER_BASE_BIND")) && *e) cfg.bind_addr = e;
    if ((e = getenv("WEATHER_PRESSURE_UNIT")) && *e) cfg.pressure_unit = e;
    if ((e = getenv("WEATHER_BASE_RESCAN")) && *e) cfg.rescan = atoi(e);

    int opt;
    while ((opt = getopt(argc, argv, "d:p:b:u:r:vVh")) != -1) {
        switch (opt) {
        case 'd': cfg.db_path = optarg; break;
        case 'p': cfg.port = atoi(optarg); break;
        case 'b': cfg.bind_addr = optarg; break;
        case 'u': cfg.pressure_unit = optarg; break;
        case 'r': cfg.rescan = atoi(optarg); break;
        case 'v': cfg.verbose = 1; break;
        case 'V': puts("weather-base " VERSION); return 0;
        default:  usage(argv[0]); return opt == 'h' ? 0 : 2;
        }
    }
    if (cfg.port < 1 || cfg.port > 65535 || cfg.rescan < 1 || strlen(cfg.db_path) >= MAX_PATH_LEN) {
        fprintf(stderr, "weather-base: некорректные параметры\n");
        return 2;
    }
    {
        static const char *units[] = { "mmhg", "hpa", "pa", "auto" };
        int ok = 0;
        for (size_t i = 0; i < sizeof units / sizeof *units; i++)
            if (strcmp(cfg.pressure_unit, units[i]) == 0) ok = 1;
        if (!ok) {
            fprintf(stderr, "weather-base: единицы давления: mmhg|hpa|pa|auto\n");
            return 2;
        }
    }

    crc_init();
    for (int i = 0; i < MAX_CONNS; i++)
        conns[i].fd = -1;

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    int lfd = listen_socket();
    if (lfd < 0)
        return 1;
    wd_init();

    fprintf(stderr, "weather-base " VERSION ": %s:%d, база %s\n", cfg.bind_addr, cfg.port, cfg.db_path);
    char st[96];
    snprintf(st, sizeof st, "READY=1\nSTATUS=Слушаю %s:%d", cfg.bind_addr, cfg.port);
    sd_notify_str(st);

    serve(lfd);

    sd_notify_str("STOPPING=1");
    for (int i = 0; i < MAX_CONNS; i++)
        if (conns[i].fd >= 0)
            conn_close(&conns[i]);
    close(lfd);
    free(dg.crc);
    return 0;
}
