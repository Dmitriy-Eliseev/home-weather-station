/*
 * Program:   weather-server
 * File:      weather-server.c
 * Created:   2026-11-25
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * weather-server - приёмник данных погодной станции.
 *
 * Принимает по TCP пакеты от станции (ESP32-S2), проверяет их и пишет в базу
 * SQLite (та же база и та же структура, что у прежней программы-сервера).
 *
 * Формат пакета (32 байта, little-endian, как на ESP32):
 *     0..7   int64   метка времени (Unix time)
 *     8..11  float   DS18B20  температура на улице
 *    12..15  float   BMP280   атмосферное давление (мм рт. ст.)
 *    16..19  float   HTU21D   влажность воздуха
 *    20..23  float   BMP280   температура в помещении
 *    24..27  float   HTU21D   температура в помещении
 *    28..31  uint32  CRC32 (как в zlib/esp_crc32_le) по байтам 0..27
 *
 * Устройство программы:
 *  - один поток и poll(): нет гонок за дескрипторы, нет зависших потоков;
 *    новое соединение станции заменяет старое (оборванное без FIN);
 *  - сторожевой таймер systemd (Type=notify, WatchdogSec): WATCHDOG=1
 *    отправляется из главного цикла, поэтому при любом зависании цикла
 *    сигналы прекращаются и systemd перезапускает программу;
 *  - при потере синхронизации потока (лишние или потерянные байты) пакет
 *    ищется заново по CRC, перезапуск соединения не нужен;
 *  - значения проверяются на правдоподобие (ошибочные датчики дают NULL, а не
 *    мусор в статистике), метка времени станции сверяется с часами сервера;
 *  - если база недоступна (заблокирована, не смонтирована, нет места), пакеты
 *    копятся в памяти (write_queue, по умолчанию 256 штук, около 8 часов) и записываются позже;
 *  - если неверно и время станции, и время сервера (часы не заведены, нет NTP), записи ждут
 *    в очереди (time_queue, по умолчанию 4320) с отметкой uptime; когда часы сервера
 *    синхронизируются, настоящее время вычисляется и записи уходят в базу;
 *  - пока часы сервера не синхронизированы, ждут в очереди и пакеты с правдоподобным временем станции
 *    (станция берёт время у этого же сервера и могла получить устаревшее), но не дольше unsynced_wait минут;
 *  - настройки читаются из /etc/weather-server.conf (параметры командной строки главнее);
 *  - значения хранятся с точностью до 4 знаков после запятой (1.4713); ограничения
 *    размера базы нет (триггер прежней программы удаляется при запуске);
 *  - база открывается на каждую запись и закрывается сразу после неё:
 *    программа не держит блокировок и сама восстанавливается после любых
 *    сбоев файловой системы; никаких каталогов не создаётся, чтобы данные
 *    не попали на системный накопитель, если /weather_fs не смонтирован.
 */

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <getopt.h>
#include <inttypes.h>
#include <math.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <sqlite3.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/timex.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define VERSION "1.0"

/* ------------------------------------------------------------------------ */
/* Настройки                                                                */
/* ------------------------------------------------------------------------ */

#define DEFAULT_CONF_FILE  "/etc/weather-server.conf"

/* Значения по умолчанию (все они переопределяются в файле настроек и/или параметрами командной строки) */
#define DEFAULT_PORT       8751
#define DEFAULT_CLIENT_IP  "192.168.3.200"
#define DEFAULT_DB_PATH    "/weather_fs/weather_data.db"
#define DEFAULT_IDLE_SEC   300      /* закрыть соединение, если станция молчит */
#define DEFAULT_BUSY_MS    5000     /* сколько ждать, если базу кто-то держит */
#define DEFAULT_PENDING    256      /* очередь записи на случай недоступной базы */
#define DEFAULT_DEFERRED   4320     /* очередь записей без точного времени: 6 суток при пакете раз в 2 минуты */
#define DEFAULT_RETRY_SEC  30       /* как часто повторять запись из очереди */
#define DEFAULT_NODATA_SEC 600      /* предупреждать, если пакетов нет дольше */
#define DEFAULT_UNSYNC_MIN 360      /* ждать синхронизации часов сервера не дольше (минут), потом верить времени станции */
#define DEFAULT_TS_TOL     150      /* допустимое расхождение часов станции и сервера, с */
#define DEFAULT_MIN_TS     1793491200LL /* 2026-11-01 00:00 UTC: раньше этой даты время считается неверным */
#define MAX_VALID_TS       4102444800LL /* 2100-01-01: время станции позже считается ошибкой */
#define NEW_PACKET_RETRY_MS 1000    /* после неудачной записи: пауза перед попыткой по новому пакету */

/* Границы значений по умолчанию (за ними значение считается ошибкой датчика) */
#define DEF_T_OUT_MIN   (-70.0)     /* DS18B20: -127 = ошибка, 85 = сброс датчика */
#define DEF_T_OUT_MAX   (60.0)
#define DEF_PRESS_MIN   (450.0)     /* мм рт. ст. */
#define DEF_PRESS_MAX   (850.0)
#define DEF_T_IN_MIN    (-40.0)
#define DEF_T_IN_MAX    (85.0)
#define DEF_HUM_MIN     (-10.0)     /* HTU21D иногда выдаёт чуть меньше 0 и больше 100 */
#define DEF_HUM_MAX     (110.0)

/* Формат пакета */
#define PKT_FLOATS     5
#define PKT_DATA_BYTES (8 + PKT_FLOATS * 4)
#define PKT_SIZE       (PKT_DATA_BYTES + 4)

/* ------------------------------------------------------------------------ */
/* Журнал                                                                   */
/* ------------------------------------------------------------------------ */

enum { LV_ERR = 3, LV_WARN = 4, LV_INFO = 6, LV_DBG = 7 };

static int g_verbose, g_quiet, g_journal;

/* Время работы системы (uptime) в мс: идёт непрерывно, не зависит от перевода часов по NTP. */
static int64_t boot_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_BOOTTIME, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int64_t mono_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void fmt_time(int64_t t, char *buf, size_t n)
{
    time_t tt = (time_t)t;
    struct tm tm;
    if (localtime_r(&tt, &tm) == NULL || strftime(buf, n, "%Y-%m-%d %H:%M:%S", &tm) == 0)
        snprintf(buf, n, "?");
}

static void logmsg(int lvl, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void logmsg(int lvl, const char *fmt, ...)
{
    char line[600];
    va_list ap;

    if ((lvl == LV_INFO && g_quiet) || (lvl == LV_DBG && !g_verbose))
        return;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    if (g_journal) {                 /* journald понимает префикс приоритета */
        fprintf(stderr, "<%d>%s\n", lvl, line);
    } else {
        char ts[32];
        fmt_time((int64_t)time(NULL), ts, sizeof ts);
        fprintf(stderr, "%s %s\n", ts, line);
    }
}

/* Сообщение не чаще одного раза в `sec` секунд (защита журнала от засорения) */
#define LOG_EVERY(sec, lvl, ...)                                              \
    do {                                                                      \
        static int64_t last_ = -1000000000LL;                                 \
        int64_t now_ = mono_ms() / 1000;                                      \
        if (now_ - last_ >= (sec)) {                                          \
            last_ = now_;                                                     \
            logmsg((lvl), __VA_ARGS__);                                       \
        }                                                                     \
    } while (0)

/* ------------------------------------------------------------------------ */
/* Конфигурация и состояние                                                 */
/* ------------------------------------------------------------------------ */

static struct {
    char db_path[512];
    char client_ip[64];
    struct in_addr client_addr;
    int any_client;
    int port;
    int idle_sec;
    int ts_tol;          /* расхождение часов, при котором берётся время сервера */
    int wal;
    int busy_ms;
    int pending_max;
    int deferred_max;
    int retry_sec;
    int nodata_sec;
    int unsync_min;      /* сколько минут ждать синхронизации часов сервера (0 - не ждать) */
    int64_t min_ts;      /* время раньше этого считается неверным */
    double t_out_min, t_out_max, press_min, press_max, t_in_min, t_in_max, hum_min, hum_max;
} cfg;

static void cfg_defaults(void)
{
    snprintf(cfg.db_path, sizeof cfg.db_path, "%s", DEFAULT_DB_PATH);
    snprintf(cfg.client_ip, sizeof cfg.client_ip, "%s", DEFAULT_CLIENT_IP);
    cfg.any_client = 0;
    cfg.port = DEFAULT_PORT;
    cfg.idle_sec = DEFAULT_IDLE_SEC;
    cfg.ts_tol = DEFAULT_TS_TOL;
    cfg.wal = 0;
    cfg.busy_ms = DEFAULT_BUSY_MS;
    cfg.pending_max = DEFAULT_PENDING;
    cfg.deferred_max = DEFAULT_DEFERRED;
    cfg.retry_sec = DEFAULT_RETRY_SEC;
    cfg.nodata_sec = DEFAULT_NODATA_SEC;
    cfg.unsync_min = DEFAULT_UNSYNC_MIN;
    cfg.min_ts = DEFAULT_MIN_TS;
    cfg.t_out_min = DEF_T_OUT_MIN;   cfg.t_out_max = DEF_T_OUT_MAX;
    cfg.press_min = DEF_PRESS_MIN;   cfg.press_max = DEF_PRESS_MAX;
    cfg.t_in_min = DEF_T_IN_MIN;     cfg.t_in_max = DEF_T_IN_MAX;
    cfg.hum_min = DEF_HUM_MIN;       cfg.hum_max = DEF_HUM_MAX;
}

static struct {
    unsigned received;   /* пакетов с верной CRC */
    unsigned stored;     /* записано в базу */
    unsigned rejected;   /* отброшено из-за непригодных данных */
    unsigned dropped;    /* потеряно при переполнении очереди */
} stats;

static volatile sig_atomic_t g_stop;

static void on_signal(int sig)
{
    (void)sig;
    g_stop = 1;
}

/* ------------------------------------------------------------------------ */
/* systemd: уведомления и сторожевой таймер                                 */
/* ------------------------------------------------------------------------ */

static int notify_fd = -1;
static struct sockaddr_un notify_addr;
static socklen_t notify_len;
static int64_t wd_interval_ms;      /* 0 - сторожевой таймер не используется */
static int64_t wd_last_ms;

static void sd_notify_init(void)
{
    const char *path = getenv("NOTIFY_SOCKET");
    const char *usec = getenv("WATCHDOG_USEC");
    const char *wpid = getenv("WATCHDOG_PID");

    if (path && (path[0] == '/' || path[0] == '@') && strlen(path) < sizeof notify_addr.sun_path) {
        notify_fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
        if (notify_fd >= 0) {
            memset(&notify_addr, 0, sizeof notify_addr);
            notify_addr.sun_family = AF_UNIX;
            memcpy(notify_addr.sun_path, path, strlen(path));
            if (path[0] == '@')
                notify_addr.sun_path[0] = '\0';      /* абстрактный сокет */
            notify_len = (socklen_t)(offsetof(struct sockaddr_un, sun_path) + strlen(path));
        }
    }
    if (usec && notify_fd >= 0 && !(wpid && (pid_t)atol(wpid) != getpid())) {
        long long us = atoll(usec);
        if (us > 0) {
            wd_interval_ms = us / 1000 / 3;          /* пинг трижды за период */
            if (wd_interval_ms < 500)
                wd_interval_ms = 500;
        }
    }
}

static void sd_notify_str(const char *msg)
{
    if (notify_fd >= 0)
        (void)sendto(notify_fd, msg, strlen(msg), MSG_NOSIGNAL,
                     (struct sockaddr *)&notify_addr, notify_len);
}

/* Вызывается из главного цикла: пока цикл крутится, systemd получает сигналы. */
static void watchdog_pet(void)
{
    int64_t now;

    if (wd_interval_ms <= 0)
        return;
    now = mono_ms();
    if (now - wd_last_ms >= wd_interval_ms) {
        wd_last_ms = now;
        sd_notify_str("WATCHDOG=1");
    }
}

/* ------------------------------------------------------------------------ */
/* CRC32 (полином 0xEDB88320, как zlib crc32() и esp_crc32_le(0, ...))      */
/* ------------------------------------------------------------------------ */

static uint32_t crc_tab[256];

static void crc_init(void)
{
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = (c & 1) ? (c >> 1) ^ 0xEDB88320u : c >> 1;
        crc_tab[i] = c;
    }
}

static uint32_t crc32_calc(const uint8_t *p, size_t n)
{
    uint32_t c = 0xFFFFFFFFu;
    while (n--)
        c = crc_tab[(c ^ *p++) & 0xFF] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

static uint32_t rd_le32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static uint64_t rd_le64(const uint8_t *p)
{
    return (uint64_t)rd_le32(p) | (uint64_t)rd_le32(p + 4) << 32;
}

static float rd_f32(const uint8_t *p)
{
    uint32_t u = rd_le32(p);
    float f;
    memcpy(&f, &u, sizeof f);
    return f;
}

/* ------------------------------------------------------------------------ */
/* Запись в базу данных                                                     */
/* ------------------------------------------------------------------------ */

typedef struct {
    int64_t ts;
    double out, press, hum, bmp_t, htu_t, in_avg;   /* NAN = нет значения (NULL) */
    int deferred;       /* 1 - точное время неизвестно, ts пока не заполнен */
    int64_t st_ts;      /* для deferred: время станции (0 - неверно), на случай если часы сервера так и не заведутся */
    int64_t boot_ms;    /* для deferred: uptime системы в момент получения пакета */
} record_t;

static const char SQL_SCHEMA[] =
    "CREATE TABLE IF NOT EXISTS \"Sensors data\" ("
    "\"ID\" INTEGER UNIQUE,"
    "\"Timestamp\" INTEGER UNIQUE,"
    "\"DS18B20_temp\" REAL,"
    "\"BMP280_press\" REAL,"
    "\"HTU21D_hum\" REAL,"
    "\"BMP280_temp\" REAL,"
    "\"HTU21D_temp\" REAL,"
    "\"BMP280_HTU21D_avg_temp\" REAL,"
    "PRIMARY KEY(\"ID\" AUTOINCREMENT));";

/* Повторная метка времени обновляет строку, не меняя её ID */
static const char SQL_INSERT[] =
    "INSERT INTO \"Sensors data\" (Timestamp, DS18B20_temp, BMP280_press, HTU21D_hum, "
    "BMP280_temp, HTU21D_temp, BMP280_HTU21D_avg_temp) VALUES (?1,?2,?3,?4,?5,?6,?7) "
    "ON CONFLICT(Timestamp) DO UPDATE SET "
    "DS18B20_temp=excluded.DS18B20_temp, BMP280_press=excluded.BMP280_press, "
    "HTU21D_hum=excluded.HTU21D_hum, BMP280_temp=excluded.BMP280_temp, "
    "HTU21D_temp=excluded.HTU21D_temp, BMP280_HTU21D_avg_temp=excluded.BMP280_HTU21D_avg_temp;";

static record_t *pending;            /* выделяется в main() по настройке write_queue */
static size_t pending_n;
static int db_failing;               /* последняя попытка записи не удалась */
static int trigger_checked;          /* ограничивающий триггер уже проверен */

/*
 * Прежняя программа ограничивала базу триггером delete_old_records (22320 записей,
 * 31 сутки). Здесь ограничения размера нет: если такой триггер остался в базе, он
 * удаляется при первом успешном открытии, иначе старые записи продолжали бы стираться.
 */
static void drop_retention_trigger(sqlite3 *db)
{
    sqlite3_stmt *st = NULL;
    int found = 0;

    if (sqlite3_prepare_v2(db, "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='delete_old_records';",
                           -1, &st, NULL) == SQLITE_OK)
        found = sqlite3_step(st) == SQLITE_ROW;
    sqlite3_finalize(st);
    if (!found) {
        trigger_checked = 1;
    } else if (sqlite3_exec(db, "DROP TRIGGER delete_old_records;", NULL, NULL, NULL) == SQLITE_OK) {
        trigger_checked = 1;
        logmsg(LV_INFO, "удалён триггер delete_old_records: ограничение базы 22320 записями снято");
    } else {
        LOG_EVERY(60, LV_WARN, "не удалось удалить триггер delete_old_records (%s): старые записи пока удаляются",
                  sqlite3_errmsg(db));
    }
}

/* Открывает базу и убеждается, что таблица на месте. NULL при ошибке. */
static sqlite3 *db_open(void)
{
    sqlite3 *db = NULL;
    char *err = NULL;
    int rc = sqlite3_open_v2(cfg.db_path, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_NOMUTEX, NULL);

    if (rc != SQLITE_OK) {
        LOG_EVERY(60, LV_ERR, "не удалось открыть базу %s: %s", cfg.db_path, db ? sqlite3_errmsg(db) : sqlite3_errstr(rc));
        sqlite3_close(db);
        return NULL;
    }
    sqlite3_busy_timeout(db, cfg.busy_ms);
    sqlite3_exec(db, "PRAGMA temp_store=MEMORY;", NULL, NULL, NULL);
    if (sqlite3_exec(db, SQL_SCHEMA, NULL, NULL, &err) != SQLITE_OK) {
        LOG_EVERY(60, LV_WARN, "база %s недоступна: %s", cfg.db_path, err ? err : "?");
        sqlite3_free(err);
        sqlite3_close(db);
        return NULL;
    }
    if (!trigger_checked)
        drop_retention_trigger(db);
    return db;
}

static void bind_d(sqlite3_stmt *st, int i, double v)
{
    if (isnan(v))
        sqlite3_bind_null(st, i);
    else
        sqlite3_bind_double(st, i, v);
}

/* Записывает всю очередь одной транзакцией. 0 - успех (очередь пуста), -1 - сбой. */
static int flush_pending(void)
{
    sqlite3 *db;
    sqlite3_stmt *st = NULL;
    char msg[200] = "";
    int failed = 0;

    if (pending_n == 0)
        return 0;
    db = db_open();
    if (!db) {
        db_failing = 1;
        return -1;
    }
    if (sqlite3_exec(db, "BEGIN IMMEDIATE;", NULL, NULL, NULL) != SQLITE_OK ||
        sqlite3_prepare_v2(db, SQL_INSERT, -1, &st, NULL) != SQLITE_OK) {
        failed = 1;
    } else {
        for (size_t i = 0; i < pending_n; i++) {
            const record_t *r = &pending[i];
            sqlite3_bind_int64(st, 1, r->ts);
            bind_d(st, 2, r->out);
            bind_d(st, 3, r->press);
            bind_d(st, 4, r->hum);
            bind_d(st, 5, r->bmp_t);
            bind_d(st, 6, r->htu_t);
            bind_d(st, 7, r->in_avg);
            if (sqlite3_step(st) != SQLITE_DONE) {
                failed = 1;
                break;
            }
            sqlite3_reset(st);
        }
    }
    if (st)
        sqlite3_finalize(st);
    if (!failed && sqlite3_exec(db, "COMMIT;", NULL, NULL, NULL) != SQLITE_OK)
        failed = 1;
    if (failed) {
        snprintf(msg, sizeof msg, "%s", sqlite3_errmsg(db));
        sqlite3_exec(db, "ROLLBACK;", NULL, NULL, NULL);
    }
    sqlite3_close(db);

    if (failed) {
        db_failing = 1;
        LOG_EVERY(60, LV_WARN, "запись в базу не удалась (%s), в очереди пакетов: %zu", msg, pending_n);
        return -1;
    }
    stats.stored += (unsigned)pending_n;
    if (db_failing)
        logmsg(LV_INFO, "запись в базу восстановлена, записано накопленных пакетов: %zu", pending_n);
    db_failing = 0;
    pending_n = 0;
    return 0;
}

static void pending_push(const record_t *r)
{
    if (pending_n == (size_t)cfg.pending_max) {          /* переполнение: теряем самую старую запись */
        memmove(pending, pending + 1, (size_t)(cfg.pending_max - 1) * sizeof pending[0]);
        pending_n--;
        stats.dropped++;
        LOG_EVERY(60, LV_ERR, "очередь записи переполнена, самые старые пакеты потеряны (всего %u)", stats.dropped);
    }
    pending[pending_n++] = *r;
}

/* Записи, у которых нет достоверного времени (ни у станции, ни у сервера). Только в памяти. */
static record_t *deferred;           /* выделяется в main() по настройке time_queue */
static size_t deferred_n;

static void deferred_push(const record_t *r)
{
    if (deferred_n == (size_t)cfg.deferred_max) {        /* переполнение: теряем самую старую запись */
        memmove(deferred, deferred + 1, (size_t)(cfg.deferred_max - 1) * sizeof deferred[0]);
        deferred_n--;
        stats.dropped++;
        LOG_EVERY(60, LV_ERR, "очередь записей без времени переполнена, самые старые потеряны (всего %u)", stats.dropped);
    }
    if (deferred_n == 0) {
        if (r->st_ts)
            logmsg(LV_WARN, "часы сервера не синхронизированы: данные ждут синхронизации (не дольше %d мин), потом будет использовано время станции",
                   cfg.unsync_min);
        else
            logmsg(LV_WARN, "время станции и сервера неверно: данные копятся в очереди до синхронизации часов сервера");
    }
    deferred[deferred_n++] = *r;
}

/* ------------------------------------------------------------------------ */
/* Разбор и проверка пакета                                                 */
/* ------------------------------------------------------------------------ */

static double in_range(double v, double lo, double hi)
{
    return (isfinite(v) && v >= lo && v <= hi) ? v : NAN;
}

static double round4(double v)
{
    return isnan(v) ? v : nearbyint(v * 10000.0) / 10000.0;
}

/* Часы ядра синхронизированы (NTP отработал)? Без NTP вообще вернёт 0 - тогда время сервера не подменяет станционное. */
static int clock_synced(void)
{
    struct timex tx;

    memset(&tx, 0, sizeof tx);
    return adjtimex(&tx) != TIME_ERROR;
}

/* Можно ли верить часам сервера. Заодно запоминает, с какого момента (по uptime) они не синхронизированы:
 * 0 - с загрузки системы (если сервис стартовал при несинхронизированных часах), -1 - сейчас синхронизированы. */
static int64_t unsynced_since_ms;

static int server_clock_ok(void)
{
    int ok = (int64_t)time(NULL) >= cfg.min_ts && clock_synced();

    if (ok)
        unsynced_since_ms = -1;
    else if (unsynced_since_ms < 0)
        unsynced_since_ms = boot_ms();                  /* синхронизация только что пропала */
    return ok;
}

/* Часы сервера не заведены слишком долго: ждать больше нельзя, дальше верим времени станции. */
static int unsynced_wait_expired(void)
{
    return cfg.unsync_min == 0 || boot_ms() - unsynced_since_ms >= (int64_t)cfg.unsync_min * 60000;
}

static int station_ts_plausible(int64_t ts)
{
    return ts >= cfg.min_ts && ts <= MAX_VALID_TS;
}

/* 0 - запись годна, -1 - пакет отбросить */
static int build_record(const uint8_t *p, record_t *r)
{
    int64_t ts = (int64_t)rd_le64(p);
    int64_t now = (int64_t)time(NULL);
    int clock_ok = server_clock_ok();                /* часам сервера можно верить */
    double f[PKT_FLOATS], hum, a, b;
    char bad[96] = "";

    for (int i = 0; i < PKT_FLOATS; i++)
        f[i] = (double)rd_f32(p + 8 + 4 * i);

    /* Метка времени.
     *  - часы сервера верны (после min_date и синхронизированы по NTP):
     *      время станции неверно или расходится с серверным больше допуска -> время сервера;
     *  - часы сервера неверны (после включения питания, пока нет NTP):
     *      станция тоже могла получить устаревшее время (её NTP-сервер - этот же сервер), поэтому
     *      запись откладывается в очередь с отметкой uptime, а настоящее время вычисляется, когда часы
     *      сервера синхронизируются (resolve_deferred). Ждать можно не дольше unsynced_wait минут:
     *      потом время станции, если оно правдоподобно, записывается как есть. */
    r->deferred = 0;
    r->boot_ms = 0;
    r->st_ts = 0;
    if (!station_ts_plausible(ts)) {
        if (clock_ok) {
            char tb[48];
            fmt_time(now, tb, sizeof tb);
            LOG_EVERY(60, LV_WARN, "неверное время станции (%" PRId64 "), использовано время сервера %s", ts, tb);
            ts = now;
        } else {
            r->deferred = 1;
            r->boot_ms = boot_ms();
            ts = 0;
        }
    } else if (clock_ok) {
        if (cfg.ts_tol >= 0 && llabs(ts - now) > cfg.ts_tol) {
            char tb[48];
            fmt_time(now, tb, sizeof tb);
            LOG_EVERY(300, LV_WARN, "часы станции и сервера расходятся на %lld с: в базу пишется время сервера %s",
                      (long long)(ts - now), tb);
            ts = now;
        }
    } else if (!unsynced_wait_expired()) {
        r->deferred = 1;
        r->boot_ms = boot_ms();
        r->st_ts = ts;
        ts = 0;
    } else {
        LOG_EVERY(600, LV_WARN, "часы сервера не синхронизированы больше %d мин: время станции записывается как есть", cfg.unsync_min);
    }

    /* значения: ошибочные становятся NULL */
    r->ts = ts;
    r->out = in_range(f[0], cfg.t_out_min, cfg.t_out_max);
    r->press = in_range(f[1], cfg.press_min, cfg.press_max);
    hum = in_range(f[2], cfg.hum_min, cfg.hum_max);
    r->hum = isnan(hum) ? hum : (hum < 0.0 ? 0.0 : hum > 100.0 ? 100.0 : hum);
    a = in_range(f[3], cfg.t_in_min, cfg.t_in_max);
    b = in_range(f[4], cfg.t_in_min, cfg.t_in_max);

    if (isnan(r->out))   strncat(bad, " DS18B20", sizeof bad - strlen(bad) - 1);
    if (isnan(r->press)) strncat(bad, " BMP280(давление)", sizeof bad - strlen(bad) - 1);
    if (isnan(r->hum))   strncat(bad, " HTU21D(влажность)", sizeof bad - strlen(bad) - 1);
    if (isnan(a))        strncat(bad, " BMP280(темп.)", sizeof bad - strlen(bad) - 1);
    if (isnan(b))        strncat(bad, " HTU21D(темп.)", sizeof bad - strlen(bad) - 1);

    /* температура в помещении: среднее двух датчиков, при отказе одного - по второму */
    r->in_avg = (!isnan(a) && !isnan(b)) ? (a + b) / 2.0 : !isnan(a) ? a : !isnan(b) ? b : NAN;

    if (isnan(r->out) && isnan(r->press) && isnan(r->hum) && isnan(r->in_avg)) {
        LOG_EVERY(60, LV_WARN, "пакет отброшен: все значения вне допустимых пределов");
        return -1;
    }
    if (bad[0])
        LOG_EVERY(300, LV_WARN, "значения вне допустимых пределов (записаны как NULL):%s", bad);

    r->bmp_t = round4(a);
    r->htu_t = round4(b);
    r->out = round4(r->out);
    r->press = round4(r->press);
    r->hum = round4(r->hum);
    r->in_avg = round4(r->in_avg);
    return 0;
}

static const char *fv(double v, char *buf, size_t n)
{
    if (isnan(v))
        snprintf(buf, n, "-");
    else
        snprintf(buf, n, "%.2f", v);
    return buf;
}

static int64_t last_packet_ms;
static int64_t last_packet_ts;
static int64_t next_flush_ms;

static void update_status(void)
{
    char st[256], tb[32] = "-";

    if (last_packet_ts)
        fmt_time(last_packet_ts, tb, sizeof tb);
    snprintf(st, sizeof st, "STATUS=принято пакетов: %u, записано: %u, отброшено: %u, в очереди: %zu, ждут синхронизации времени: %zu; последний: %s",
             stats.received, stats.stored, stats.rejected, pending_n, deferred_n, tb);
    sd_notify_str(st);
}

/* Возвращает 1, если пакет поставлен в очередь на запись. */
static int handle_packet(const uint8_t *p)
{
    record_t r;
    char tb[48], b1[24], b2[24], b3[24], b4[24];

    stats.received++;
    last_packet_ms = mono_ms();
    if (build_record(p, &r) != 0) {
        stats.rejected++;
        return 0;
    }
    if (r.deferred) {
        snprintf(tb, sizeof tb, "(время неизвестно)");
    } else {
        last_packet_ts = r.ts;
        fmt_time(r.ts, tb, sizeof tb);
    }
    logmsg(LV_INFO, "пакет %s: улица %s °C, давление %s мм рт. ст., влажность %s %%, помещение %s °C",
           tb, fv(r.out, b1, sizeof b1), fv(r.press, b2, sizeof b2),
           fv(r.hum, b3, sizeof b3), fv(r.in_avg, b4, sizeof b4));

    if (r.deferred) {
        deferred_push(&r);
        return 0;
    }
    pending_push(&r);
    return 1;
}

/* Одна запись в базу на всю пачку пакетов. После неудачи новые пакеты вызывают повторную попытку
 * не чаще чем раз в NEW_PACKET_RETRY_MS, а таймер - раз в write_retry секунд: иначе при заблокированной
 * базе пачка пакетов остановила бы главный цикл (и сторожевой таймер) на busy_timeout * число пакетов. */
static int64_t last_fail_ms = -NEW_PACKET_RETRY_MS;

static int flush_attempt(void)
{
    if (flush_pending() != 0) {
        last_fail_ms = mono_ms();
        next_flush_ms = last_fail_ms + (int64_t)cfg.retry_sec * 1000;
        return -1;
    }
    return 0;
}

static void flush_new_packets(void)
{
    if (pending_n > 0 && mono_ms() - last_fail_ms >= NEW_PACKET_RETRY_MS)
        flush_attempt();
}

static void flush_if_due(void)
{
    if (pending_n > 0 && mono_ms() >= next_flush_ms)
        flush_attempt();
}

/* Часы сервера синхронизировались: вычисляем настоящее время записей из очереди и передаём их на запись.
 * Время записи = текущее время - (uptime сейчас - uptime в момент получения пакета). Передаём порциями
 * по размеру очереди записи, чтобы её не переполнить. */
static void resolve_deferred(void)
{
    int64_t now, bnow;
    size_t moved = 0, total = deferred_n;
    char tb[32] = "";

    if (deferred_n == 0)
        return;
    now = (int64_t)time(NULL);
    if (now < cfg.min_ts || !clock_synced())
        return;
    if (pending_n > 0 && mono_ms() < next_flush_ms)      /* база недоступна: подождём */
        return;
    bnow = boot_ms();

    while (deferred_n > 0 && pending_n < (size_t)cfg.pending_max) {
        size_t k = (size_t)cfg.pending_max - pending_n;
        if (k > deferred_n)
            k = deferred_n;
        for (size_t i = 0; i < k; i++) {
            record_t r = deferred[i];
            r.ts = now - (bnow - r.boot_ms + 500) / 1000;
            r.deferred = 0;
            if (r.ts < cfg.min_ts) {                   /* не должно случаться */
                stats.rejected++;
                continue;
            }
            if (moved == 0)
                fmt_time(r.ts, tb, sizeof tb);
            pending_push(&r);
            moved++;
        }
        memmove(deferred, deferred + k, (deferred_n - k) * sizeof deferred[0]);
        deferred_n -= k;
        if (flush_attempt() != 0)
            break;
        watchdog_pet();
    }
    if (moved > 0 || deferred_n == 0)
        logmsg(LV_INFO, "часы сервера синхронизированы: время вычислено для записей из очереди: %zu из %zu (самая ранняя: %s), осталось ждать: %zu",
               moved, total, tb, deferred_n);
    update_status();
}

/* Срок ожидания синхронизации часов сервера вышел: записи, у которых было правдоподобное время станции,
 * записываем по нему (время станции без проверки - лучше, чем никакого). Записи без времени станции ждут дальше. */
static void release_waiting_deferred(void)
{
    size_t moved = 0;

    if (deferred_n == 0)
        return;
    if (pending_n > 0 && mono_ms() < next_flush_ms)      /* база недоступна: подождём */
        return;
    while (deferred_n > 0) {
        size_t room = (size_t)cfg.pending_max - pending_n, keep = 0, took = 0;

        for (size_t i = 0; i < deferred_n; i++) {
            if (deferred[i].st_ts && took < room) {
                record_t r = deferred[i];
                r.ts = r.st_ts;
                r.deferred = 0;
                pending_push(&r);
                took++;
            } else {
                deferred[keep++] = deferred[i];
            }
        }
        deferred_n = keep;
        moved += took;
        if (took == 0 || flush_attempt() != 0)
            break;
        watchdog_pet();
    }
    if (moved > 0) {
        logmsg(LV_WARN, "часы сервера не синхронизированы больше %d мин: %zu записей из очереди записаны по времени станции",
               cfg.unsync_min, moved);
        update_status();
    }
}

/* ------------------------------------------------------------------------ */
/* Соединение со станцией                                                   */
/* ------------------------------------------------------------------------ */

struct conn {
    int fd;
    char ip[INET_ADDRSTRLEN];
    uint8_t buf[4096];
    size_t len;          /* байт в буфере */
    size_t junk;         /* пропущено байт при поиске пакета */
    unsigned packets;
    int64_t last_ms;     /* время последних данных */
};

static void close_client(struct conn *c, const char *why)
{
    if (c->fd < 0)
        return;
    if (c->junk + c->len > 0)
        LOG_EVERY(60, LV_WARN, "%s: %zu байт не распознано как пакет (ошибка CRC или обрыв передачи)",
                  c->ip, c->junk + c->len);
    logmsg(LV_DBG, "соединение с %s закрыто: %s (пакетов принято: %u)", c->ip, why, c->packets);
    close(c->fd);
    c->fd = -1;
    c->len = c->junk = 0;
    c->packets = 0;
}

/* Ищет в буфере пакеты с верной CRC; при сбое синхронизации сдвигается по байту. */
static void process_buffer(struct conn *c)
{
    size_t i = 0;
    int queued = 0;

    while (c->len - i >= PKT_SIZE) {
        const uint8_t *p = c->buf + i;
        if (crc32_calc(p, PKT_DATA_BYTES) == rd_le32(p + PKT_DATA_BYTES)) {
            if (c->junk) {
                LOG_EVERY(60, LV_WARN, "%s: перед пакетом пропущено %zu байт (потеря синхронизации или ошибка CRC)",
                          c->ip, c->junk);
                c->junk = 0;
            }
            queued += handle_packet(p);
            c->packets++;
            i += PKT_SIZE;
        } else {
            i++;
            c->junk++;
        }
    }
    if (i) {
        memmove(c->buf, c->buf + i, c->len - i);
        c->len -= i;
    }
    if (queued)
        flush_new_packets();
    if (i)
        update_status();
    watchdog_pet();
}

/* Дочитывает всё, что уже пришло по соединению (перед его заменой), чтобы не терять пакеты. */
static void client_drain(struct conn *c)
{
    for (int i = 0; i < 256 && c->fd >= 0; i++) {
        ssize_t n = recv(c->fd, c->buf + c->len, sizeof c->buf - c->len, 0);
        if (n <= 0)
            break;
        c->len += (size_t)n;
        process_buffer(c);
    }
}

static void client_read(struct conn *c)
{
    ssize_t n = recv(c->fd, c->buf + c->len, sizeof c->buf - c->len, 0);

    if (n > 0) {
        c->len += (size_t)n;
        c->last_ms = mono_ms();
        process_buffer(c);
    } else if (n == 0) {
        close_client(c, "станция закрыла соединение");
    } else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
        close_client(c, strerror(errno));
    }
}

static void accept_clients(int lfd, struct conn *c)
{
    for (;;) {
        struct sockaddr_in a;
        socklen_t al = sizeof a;
        char ip[INET_ADDRSTRLEN];
        int fd = accept4(lfd, (struct sockaddr *)&a, &al, SOCK_NONBLOCK | SOCK_CLOEXEC);

        if (fd < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK)
                return;
            if (errno == EINTR || errno == ECONNABORTED)
                continue;
            LOG_EVERY(60, LV_ERR, "accept: %s", strerror(errno));
            usleep(100000);                  /* например, кончились дескрипторы - не крутимся впустую */
            return;
        }
        inet_ntop(AF_INET, &a.sin_addr, ip, sizeof ip);
        if (!cfg.any_client && a.sin_addr.s_addr != cfg.client_addr.s_addr) {
            LOG_EVERY(60, LV_WARN, "отклонено соединение с неразрешённого адреса %s", ip);
            close(fd);
            continue;
        }
        if (c->fd >= 0) {                    /* станция переподключилась: старое соединение мертво */
            client_drain(c);                 /* но то, что по нему успело прийти, обрабатываем */
            close_client(c, "заменено новым соединением");
        }

        int on = 1, idle = 30, intvl = 10, cnt = 3;
        setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &on, sizeof on);
        setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof idle);
        setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof intvl);
        setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof cnt);

        c->fd = fd;
        c->len = c->junk = 0;
        c->packets = 0;
        c->last_ms = mono_ms();
        snprintf(c->ip, sizeof c->ip, "%s", ip);
        logmsg(LV_DBG, "подключилась станция %s:%d", ip, ntohs(a.sin_port));
    }
}

/* ------------------------------------------------------------------------ */
/* Основной цикл                                                            */
/* ------------------------------------------------------------------------ */

/* Открывает слушающий сокет; при ошибке возвращает -1 (вызывающий повторит позже). */
static int open_listener(void)
{
    struct sockaddr_in addr;
    int on = 1, fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);

    if (fd < 0) {
        LOG_EVERY(60, LV_ERR, "socket: %s", strerror(errno));
        return -1;
    }
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons((uint16_t)cfg.port);
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr) < 0) {
        LOG_EVERY(60, LV_ERR, "не удалось занять порт %d: %s%s (повтор каждые 5 с)", cfg.port, strerror(errno),
                  errno == EADDRINUSE ? " (порт занят: остановите прежнюю программу-сервер)" : "");
        close(fd);
        return -1;
    }
    if (listen(fd, 128) < 0) {
        LOG_EVERY(60, LV_ERR, "listen: %s", strerror(errno));
        close(fd);
        return -1;
    }
    return fd;
}

static void run(int lfd)
{
    struct conn c;
    int64_t next_listen_ms = 0;

    memset(&c, 0, sizeof c);
    c.fd = -1;
    last_packet_ms = mono_ms();

    while (!g_stop) {
        struct pollfd fds[2];
        nfds_t n = 0;
        int pr;
        int64_t now;

        watchdog_pet();

        if (lfd < 0 && mono_ms() >= next_listen_ms) {
            lfd = open_listener();
            if (lfd >= 0)
                logmsg(LV_INFO, "порт %d открыт, ожидаю станцию %s", cfg.port, cfg.client_ip);
            else
                next_listen_ms = mono_ms() + 5000;
        }
        if (lfd >= 0) {
            fds[n].fd = lfd;
            fds[n].events = POLLIN;
            n++;
        }
        if (c.fd >= 0) {
            fds[n].fd = c.fd;
            fds[n].events = POLLIN;
            n++;
        }
        pr = poll(fds, n, 1000);
        if (pr < 0) {
            if (errno == EINTR)
                continue;
            logmsg(LV_ERR, "poll: %s", strerror(errno));
            usleep(100000);
            continue;
        }
        if (pr > 0) {
            /* сначала данные текущего соединения, потом новые подключения */
            if (c.fd >= 0 && (fds[n - 1].revents & (POLLIN | POLLHUP | POLLERR)))
                client_read(&c);
            if (lfd >= 0 && (fds[0].revents & POLLIN))
                accept_clients(lfd, &c);
        }

        now = mono_ms();
        if (c.fd >= 0 && cfg.idle_sec > 0 && now - c.last_ms > (int64_t)cfg.idle_sec * 1000) {
            logmsg(LV_WARN, "станция %s молчит больше %d с, соединение закрыто", c.ip, cfg.idle_sec);
            close_client(&c, "нет данных");
        }
        if (!server_clock_ok() && unsynced_wait_expired())
            release_waiting_deferred();
        resolve_deferred();
        flush_if_due();
        if (now - last_packet_ms > (int64_t)cfg.nodata_sec * 1000)
            LOG_EVERY(1800, LV_WARN, "нет данных от станции уже %lld мин", (long long)((now - last_packet_ms) / 60000));
    }
    close_client(&c, "остановка");
    if (lfd >= 0)
        close(lfd);
}

/* ------------------------------------------------------------------------ */
/* Запуск                                                                   */
/* ------------------------------------------------------------------------ */

/* ------------------------------------------------------------------------ */
/* Файл настроек                                                            */
/* ------------------------------------------------------------------------ */

enum { K_INT, K_DBL, K_STR, K_BOOL, K_DATE, K_LOG, K_IP };

static const struct key {
    const char *name;
    int type;
    void *ptr;
    size_t size;         /* K_STR: размер буфера */
    double lo, hi;       /* K_INT, K_DBL: допустимый диапазон */
} KEYS[] = {
    { "port",            K_INT,  &cfg.port,         0,                       1, 65535 },
    { "station_ip",      K_IP,   cfg.client_ip,     sizeof cfg.client_ip,    0, 0 },
    { "database",        K_STR,  cfg.db_path,       sizeof cfg.db_path,      0, 0 },
    { "idle_timeout",    K_INT,  &cfg.idle_sec,     0,                       0, 86400 },
    { "clock_tolerance", K_INT,  &cfg.ts_tol,       0,                       0, 1000000000 },
    { "unsynced_wait",   K_INT,  &cfg.unsync_min,   0,                       0, 43200 },
    { "min_date",        K_DATE, &cfg.min_ts,       0,                       0, 0 },
    { "wal",             K_BOOL, &cfg.wal,          0,                       0, 0 },
    { "log_level",       K_LOG,  NULL,              0,                       0, 0 },
    { "db_busy_timeout", K_INT,  &cfg.busy_ms,      0,                       100, 60000 },
    { "write_queue",     K_INT,  &cfg.pending_max,  0,                       16, 100000 },
    { "write_retry",     K_INT,  &cfg.retry_sec,    0,                       1, 3600 },
    { "time_queue",      K_INT,  &cfg.deferred_max, 0,                       16, 200000 },
    { "no_data_warning", K_INT,  &cfg.nodata_sec,   0,                       30, 86400 },
    { "outdoor_temp_min", K_DBL, &cfg.t_out_min,    0,                       -100, 150 },
    { "outdoor_temp_max", K_DBL, &cfg.t_out_max,    0,                       -100, 150 },
    { "pressure_min",    K_DBL,  &cfg.press_min,    0,                       100, 1200 },
    { "pressure_max",    K_DBL,  &cfg.press_max,    0,                       100, 1200 },
    { "indoor_temp_min", K_DBL,  &cfg.t_in_min,     0,                       -100, 150 },
    { "indoor_temp_max", K_DBL,  &cfg.t_in_max,     0,                       -100, 150 },
    { "humidity_min",    K_DBL,  &cfg.hum_min,      0,                       -100, 100 },
    { "humidity_max",    K_DBL,  &cfg.hum_max,      0,                       0, 200 },
};
#define NKEYS (sizeof KEYS / sizeof KEYS[0])

static int cfg_warnings;

static void cfg_warn(const char *path, int line, const char *fmt, ...)
{
    char msg[256];
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    cfg_warnings++;
    logmsg(LV_WARN, "%s, строка %d: %s", path, line, msg);
}

static int parse_bool(const char *v, int *out)
{
    static const char *const yes[] = { "yes", "true", "on", "1", "да" };
    static const char *const no[] = { "no", "false", "off", "0", "нет" };

    for (size_t i = 0; i < sizeof yes / sizeof yes[0]; i++) {
        if (strcasecmp(v, yes[i]) == 0) { *out = 1; return 0; }
        if (strcasecmp(v, no[i]) == 0) { *out = 0; return 0; }
    }
    return -1;
}

/* Применяет одну строку "ключ = значение". 0 - принято, -1 - отклонено (сообщение уже выдано). */
static int cfg_apply(const char *path, int line, const char *key, const char *val)
{
    for (size_t i = 0; i < NKEYS; i++) {
        const struct key *k = &KEYS[i];
        char *end;

        if (strcasecmp(key, k->name) != 0)
            continue;
        switch (k->type) {
        case K_INT: {
            long v = strtol(val, &end, 10);
            if (*val == '\0' || *end != '\0' || v < (long)k->lo || v > (long)k->hi) {
                cfg_warn(path, line, "%s: значение «%s» недопустимо (целое от %.0f до %.0f), оставлено %d",
                         k->name, val, k->lo, k->hi, *(int *)k->ptr);
                return -1;
            }
            *(int *)k->ptr = (int)v;
            return 0;
        }
        case K_DBL: {
            double v = strtod(val, &end);
            if (*val == '\0' || *end != '\0' || !isfinite(v) || v < k->lo || v > k->hi) {
                cfg_warn(path, line, "%s: значение «%s» недопустимо (число от %.0f до %.0f), оставлено %g",
                         k->name, val, k->lo, k->hi, *(double *)k->ptr);
                return -1;
            }
            *(double *)k->ptr = v;
            return 0;
        }
        case K_STR:
            if (val[0] != '/' || strlen(val) >= k->size) {
                cfg_warn(path, line, "%s: нужен абсолютный путь (до %zu символов), оставлено %s",
                         k->name, k->size - 1, (char *)k->ptr);
                return -1;
            }
            snprintf((char *)k->ptr, k->size, "%s", val);
            return 0;
        case K_IP: {
            struct in_addr a;
            if (strcmp(val, "any") != 0 && inet_pton(AF_INET, val, &a) != 1) {
                cfg_warn(path, line, "%s: «%s» - не IPv4-адрес (или слово any), оставлено %s", k->name, val, (char *)k->ptr);
                return -1;
            }
            snprintf((char *)k->ptr, k->size, "%s", val);
            return 0;
        }
        case K_BOOL: {
            int b;
            if (parse_bool(val, &b) != 0) {
                cfg_warn(path, line, "%s: «%s» - нужно yes или no, оставлено %s", k->name, val, *(int *)k->ptr ? "yes" : "no");
                return -1;
            }
            *(int *)k->ptr = b;
            return 0;
        }
        case K_DATE: {
            struct tm tm;
            memset(&tm, 0, sizeof tm);
            end = strptime(val, "%Y-%m-%d", &tm);
            if (!end || *end != '\0' || tm.tm_year < 100) {
                cfg_warn(path, line, "%s: «%s» - нужна дата в виде ГГГГ-ММ-ДД (не раньше 2000-01-01), оставлено без изменений", k->name, val);
                return -1;
            }
            *(int64_t *)k->ptr = (int64_t)timegm(&tm);
            return 0;
        }
        case K_LOG:
            if (strcasecmp(val, "quiet") == 0)        { g_quiet = 1; g_verbose = 0; }
            else if (strcasecmp(val, "normal") == 0)  { g_quiet = 0; g_verbose = 0; }
            else if (strcasecmp(val, "verbose") == 0) { g_quiet = 0; g_verbose = 1; }
            else {
                cfg_warn(path, line, "%s: «%s» - нужно quiet, normal или verbose", k->name, val);
                return -1;
            }
            return 0;
        }
    }
    cfg_warn(path, line, "неизвестный параметр «%s»", key);
    return -1;
}

/* Читает файл настроек. Возвращает 0 - прочитан, 1 - файла нет, -1 - не удалось прочитать.
 * Ошибочные строки не мешают запуску: они пропускаются с предупреждением, остаётся значение по умолчанию. */
static int cfg_load(const char *path)
{
    FILE *f = fopen(path, "r");
    char buf[1024];
    int line = 0;

    if (!f)
        return errno == ENOENT ? 1 : -1;
    while (fgets(buf, sizeof buf, f)) {
        char *s = buf, *eq, *key, *val, *e;

        line++;
        if (!strchr(buf, '\n') && !feof(f)) {            /* слишком длинная строка: пропускаем остаток */
            int ch;
            while ((ch = fgetc(f)) != '\n' && ch != EOF)
                ;
            cfg_warn(path, line, "строка длиннее %zu символов пропущена", sizeof buf - 1);
            continue;
        }
        if (line == 1 && (unsigned char)s[0] == 0xEF && (unsigned char)s[1] == 0xBB && (unsigned char)s[2] == 0xBF)
            s += 3;                                      /* BOM */
        /* комментарий: # или ; в начале строки либо после пробела */
        for (e = s; *e; e++)
            if ((*e == '#' || *e == ';') && (e == s || e[-1] == ' ' || e[-1] == '\t')) {
                *e = '\0';
                break;
            }
        while (*s == ' ' || *s == '\t')
            s++;
        e = s + strlen(s);
        while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\n' || e[-1] == '\r'))
            *--e = '\0';
        if (*s == '\0')
            continue;
        eq = strchr(s, '=');
        if (!eq) {
            cfg_warn(path, line, "ожидалось «параметр = значение»");
            continue;
        }
        *eq = '\0';
        key = s;
        e = eq;
        while (e > key && (e[-1] == ' ' || e[-1] == '\t'))
            *--e = '\0';
        val = eq + 1;
        while (*val == ' ' || *val == '\t')
            val++;
        e = val + strlen(val);
        if (e - val >= 2 && val[0] == '"' && e[-1] == '"') {   /* значение в кавычках */
            val++;
            e[-1] = '\0';
        }
        cfg_apply(path, line, key, val);
    }
    if (ferror(f)) {                                     /* например, вместо файла указан каталог */
        int err = errno;
        fclose(f);
        errno = err;
        return -1;
    }
    fclose(f);
    return 0;
}

/* Проверки согласованности после чтения всех настроек; нарушенные пары возвращаются к значениям по умолчанию. */
static void cfg_validate(void)
{
    if (cfg.t_out_min >= cfg.t_out_max) {
        logmsg(LV_WARN, "настройки: outdoor_temp_min должен быть меньше outdoor_temp_max, использованы значения по умолчанию");
        cfg.t_out_min = DEF_T_OUT_MIN; cfg.t_out_max = DEF_T_OUT_MAX; cfg_warnings++;
    }
    if (cfg.press_min >= cfg.press_max) {
        logmsg(LV_WARN, "настройки: pressure_min должен быть меньше pressure_max, использованы значения по умолчанию");
        cfg.press_min = DEF_PRESS_MIN; cfg.press_max = DEF_PRESS_MAX; cfg_warnings++;
    }
    if (cfg.t_in_min >= cfg.t_in_max) {
        logmsg(LV_WARN, "настройки: indoor_temp_min должен быть меньше indoor_temp_max, использованы значения по умолчанию");
        cfg.t_in_min = DEF_T_IN_MIN; cfg.t_in_max = DEF_T_IN_MAX; cfg_warnings++;
    }
    if (cfg.hum_min >= cfg.hum_max) {
        logmsg(LV_WARN, "настройки: humidity_min должен быть меньше humidity_max, использованы значения по умолчанию");
        cfg.hum_min = DEF_HUM_MIN; cfg.hum_max = DEF_HUM_MAX; cfg_warnings++;
    }
}

/* Печать действующих настроек (параметр -T) в формате файла настроек. */
static void cfg_print(void)
{
    char d[32];
    time_t t = (time_t)cfg.min_ts;
    struct tm tm;

    gmtime_r(&t, &tm);
    strftime(d, sizeof d, "%Y-%m-%d", &tm);
    printf("port = %d\nstation_ip = %s\ndatabase = %s\nidle_timeout = %d\nclock_tolerance = %d\nunsynced_wait = %d\nmin_date = %s\n"
           "wal = %s\nlog_level = %s\ndb_busy_timeout = %d\nwrite_queue = %d\nwrite_retry = %d\ntime_queue = %d\n"
           "no_data_warning = %d\noutdoor_temp_min = %g\noutdoor_temp_max = %g\npressure_min = %g\npressure_max = %g\n"
           "indoor_temp_min = %g\nindoor_temp_max = %g\nhumidity_min = %g\nhumidity_max = %g\n",
           cfg.port, cfg.client_ip, cfg.db_path, cfg.idle_sec, cfg.ts_tol, cfg.unsync_min, d, cfg.wal ? "yes" : "no",
           g_quiet ? "quiet" : g_verbose ? "verbose" : "normal", cfg.busy_ms, cfg.pending_max, cfg.retry_sec,
           cfg.deferred_max, cfg.nodata_sec, cfg.t_out_min, cfg.t_out_max, cfg.press_min, cfg.press_max,
           cfg.t_in_min, cfg.t_in_max, cfg.hum_min, cfg.hum_max);
}

/* ------------------------------------------------------------------------ */
/* Запуск                                                                   */
/* ------------------------------------------------------------------------ */

static void usage(const char *prog)
{
    printf("weather-server %s - приёмник данных погодной станции\n\n"
           "Использование: %s [параметры]\n"
           "Постоянные настройки хранятся в файле %s (см. пример weather-server.conf.example).\n"
           "Параметры командной строки главнее файла настроек:\n"
           "  -f ФАЙЛ   файл настроек             (по умолчанию %s)\n"
           "  -T        проверить настройки, напечатать действующие и выйти (код 1 при ошибках в файле)\n"
           "  -d ФАЙЛ   база данных SQLite        (по умолчанию %s)\n"
           "  -p ПОРТ   порт для станции          (по умолчанию %d)\n"
           "  -c АДРЕС  IP станции, 'any' - любой (по умолчанию %s)\n"
           "  -t СЕК    таймаут молчания станции  (по умолчанию %d, 0 - без таймаута)\n"
           "  -s СЕК    допуск расхождения часов станции и сервера (по умолчанию %d); при большем\n"
           "            расхождении в базу пишется время сервера\n"
           "  -u МИН    пока часы сервера не синхронизированы, пакеты ждут в очереди не дольше этого\n"
           "            числа минут (по умолчанию %d), затем принимается время станции; 0 - не ждать\n"
           "  -w        включить режим журнала WAL в базе (читатели не блокируют запись)\n"
           "  -q        меньше сообщений: только предупреждения и ошибки\n"
           "  -v        подробные сообщения (подключения и отключения)\n"
           "  -V        показать версию\n"
           "  -h        эта справка\n",
           VERSION, prog, DEFAULT_CONF_FILE, DEFAULT_CONF_FILE, DEFAULT_DB_PATH, DEFAULT_PORT, DEFAULT_CLIENT_IP,
           DEFAULT_IDLE_SEC, DEFAULT_TS_TOL, DEFAULT_UNSYNC_MIN);
}

static int parse_int(const char *s, int lo, int hi, const char *what)
{
    char *end;
    long v = strtol(s, &end, 10);

    if (*s == '\0' || *end != '\0' || v < lo || v > hi) {
        fprintf(stderr, "Неверное значение для %s: %s\n", what, s);
        exit(2);
    }
    return (int)v;
}

int main(int argc, char **argv)
{
    int opt, lfd, check_only = 0, explicit_conf = 0, rc;
    const char *conf = DEFAULT_CONF_FILE;
    struct sigaction sa;
    sqlite3 *db;

    g_journal = getenv("JOURNAL_STREAM") != NULL;
    cfg_defaults();

    /* проход 1: только -f, -T, -V, -h (файл настроек нужно найти до разбора остальных параметров) */
    while ((opt = getopt(argc, argv, "d:p:c:t:s:u:f:TwqvVh")) != -1) {
        switch (opt) {
        case 'f': conf = optarg; explicit_conf = 1; break;
        case 'T': check_only = 1; break;
        case 'V': printf("weather-server %s\n", VERSION); return 0;
        case 'h': usage(argv[0]); return 0;
        case 'd': case 'p': case 'c': case 't': case 's': case 'u': case 'w': case 'q': case 'v': break;
        default: usage(argv[0]); return 2;
        }
    }

    /* файл настроек: значения по умолчанию < файл < командная строка */
    rc = cfg_load(conf);
    if (rc < 0) {
        logmsg(LV_ERR, "не удалось прочитать файл настроек %s: %s", conf, strerror(errno));
        if (explicit_conf)
            return 2;
        cfg_warnings++;
    } else if (rc > 0) {
        if (explicit_conf) {
            fprintf(stderr, "Файл настроек не найден: %s\n", conf);
            return 2;
        }
        conf = NULL;                                     /* файла нет - работаем со значениями по умолчанию */
    }

    /* проход 2: параметры командной строки */
    optind = 1;
    while ((opt = getopt(argc, argv, "d:p:c:t:s:u:f:TwqvVh")) != -1) {
        switch (opt) {
        case 'd': snprintf(cfg.db_path, sizeof cfg.db_path, "%s", optarg); break;
        case 'p': cfg.port = parse_int(optarg, 1, 65535, "-p"); break;
        case 'c': snprintf(cfg.client_ip, sizeof cfg.client_ip, "%s", optarg); break;
        case 't': cfg.idle_sec = parse_int(optarg, 0, 86400, "-t"); break;
        case 's': cfg.ts_tol = parse_int(optarg, 0, 1000000000, "-s"); break;
        case 'u': cfg.unsync_min = parse_int(optarg, 0, 43200, "-u"); break;
        case 'w': cfg.wal = 1; break;
        case 'q': g_quiet = 1; g_verbose = 0; break;
        case 'v': g_verbose = 1; g_quiet = 0; break;
        default: break;
        }
    }
    cfg_validate();
    if (strcmp(cfg.client_ip, "any") == 0) {
        cfg.any_client = 1;
    } else if (inet_pton(AF_INET, cfg.client_ip, &cfg.client_addr) != 1) {
        fprintf(stderr, "Неверный IP-адрес станции: %s\n", cfg.client_ip);
        return 2;
    }
    if (check_only) {
        printf("# файл настроек: %s\n", conf ? conf : "не найден, значения по умолчанию");
        cfg_print();
        return cfg_warnings ? 1 : 0;
    }

    pending = calloc((size_t)cfg.pending_max, sizeof *pending);
    deferred = calloc((size_t)cfg.deferred_max, sizeof *deferred);
    if (!pending || !deferred) {
        logmsg(LV_ERR, "не хватает памяти для очередей");
        return 1;
    }

    crc_init();
    sd_notify_init();

    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;               /* без SA_RESTART: poll() прерывается сигналом */
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
    signal(SIGHUP, SIG_IGN);

    logmsg(LV_INFO, "weather-server %s: порт %d, станция %s, база %s, настройки: %s", VERSION, cfg.port, cfg.client_ip,
           cfg.db_path, conf ? conf : "файла нет, значения по умолчанию");

    /* порт открывается в главном цикле (с повтором): если он занят, сервис не уходит в цикл рестартов */
    lfd = open_listener();

    /* проверка базы при старте; если недоступна - работаем и копим пакеты в памяти */
    db = db_open();
    if (db) {
        if (cfg.wal) {
            char *err = NULL;
            if (sqlite3_exec(db, "PRAGMA journal_mode=WAL;", NULL, NULL, &err) == SQLITE_OK)
                logmsg(LV_INFO, "режим журнала базы: WAL");
            else
                logmsg(LV_WARN, "не удалось включить WAL: %s", err ? err : "?");
            sqlite3_free(err);
        }
        sqlite3_close(db);
        logmsg(LV_INFO, "база данных готова");
    } else {
        logmsg(LV_WARN, "база данных пока недоступна, пакеты будут копиться в памяти");
    }

    sd_notify_str("READY=1\nSTATUS=ожидание данных от станции");
    wd_last_ms = mono_ms();
    run(lfd);

    /* остановка: последняя попытка записать накопленное */
    sd_notify_str("STOPPING=1");
    resolve_deferred();
    if (pending_n > 0 && flush_pending() != 0)
        logmsg(LV_ERR, "при остановке потеряно пакетов: %zu", pending_n);
    if (deferred_n > 0)
        logmsg(LV_ERR, "при остановке потеряно записей без времени: %zu", deferred_n);
    logmsg(LV_INFO, "остановлен: принято пакетов %u, записано %u, отброшено %u", stats.received, stats.stored, stats.rejected);
    return 0;
}
