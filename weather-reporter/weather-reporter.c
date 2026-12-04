/*
 * Program:   weather-reporter
 * File:      weather-reporter.c
 * Created:   2026-11-14
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * weather-reporter - отчёт со статистикой по данным погодной станции.
 *
 * Читает базу SQLite3 (только чтение), считает по каждому датчику среднее,
 * минимум и максимум за запрошенный период и сохраняет текстовый отчёт.
 *
 * Заменяет прежнюю программу weather_stats_reporter (C++): режимы, опции,
 * порядок аргументов и текст отчёта совместимы с ней.
 * Сборка: make (нужны компилятор C и libsqlite3-dev).
 *
 * Коды возврата: 0 - успех, 1 - ошибка выполнения (БД, запись файла),
 *                2 - неверные аргументы командной строки.
 */

#define _POSIX_C_SOURCE 200809L

#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <sqlite3.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define VERSION         "2.2.0"
#define DEFAULT_DB      "/weather_fs/weather_data.db"
#define DEFAULT_REPORT  "/weather_fs/weather_stats_report.txt"
#define BUSY_TIMEOUT_MS 10000   /* сколько ждать, если базу в этот момент пишет станция */
#define STATION_CYCLE_SEC   120   /* станция присылает одну запись за цикл в 2 минуты */
#define COVERAGE_SHOW_BELOW 90.0  /* строку «Покрытие данными» выводим при покрытии ниже, % */
#define DEFAULT_CONFIG  "/etc/weather-mail.conf"   /* отсюда берётся workday_start */
#define DEFAULT_WORKDAY_SEC (6 * 3600)             /* начало рабочего дня по умолчанию: 06:00 */
#define MAX_POSITIONAL  6
#define ERRLEN          512

enum { RC_OK = 0, RC_RUNTIME = 1, RC_USAGE = 2 };

/* ------------------------------------------------------------------------
 * Описание датчиков: единственное место, где перечислены столбцы и подписи
 * ------------------------------------------------------------------------ */

typedef struct {
    const char *full_name;   /* для детализированного отчёта */
    const char *short_name;  /* для упрощённого отчёта */
    const char *column;      /* столбец в таблице "Sensors data" */
    const char *unit;
    bool        neuter;      /* средний род: «Среднее», а не «Средняя» */
} Sensor;

static const Sensor SENSORS[] = {
    {"Температура на улице (DS18B20)",                   "Температура на улице",
     "DS18B20_temp",           "°C",         false},
    {"Атмосферное давление (BMP280)",                    "Атмосферное давление",
     "BMP280_press",           "мм рт. ст.", true},
    {"Влажность воздуха (HTU21D)",                       "Влажность воздуха",
     "HTU21D_hum",             "%",          false},
    {"Средняя температура в помещении (BMP280 & HTU21D)", "Температура в помещении",
     "BMP280_HTU21D_avg_temp", "°C",         false},
};
#define NSENSORS (sizeof SENSORS / sizeof SENSORS[0])

typedef struct {
    int64_t count;           /* сколько корректных значений; 0 - данных нет */
    double  avg, min, max;
} Stat;

typedef struct {
    int64_t rows;            /* записей в периоде */
    bool    has_range;
    int64_t first_ts, last_ts;
    Stat    stats[NSENSORS];
} Result;

typedef struct {
    const char *description;
    int64_t     start, end;  /* Epoch Time, секунды */
} Period;

typedef struct {
    const char *name;
    int64_t     seconds;
    bool        since_midnight;
    const char *description;
} Preset;

static const Preset PRESETS[] = {
    {"1h",    3600,      false, "Последний 1 час"},
    {"24h",   86400,     false, "Последние сутки"},
    {"7d",    7 * 86400, false, "Последние 7 дней"},
    {"31d",   31 * 86400, false, "Последний месяц (31 день)"},
    {"today", 0,         true,  "С начала текущих суток"},
};
#define NPRESETS (sizeof PRESETS / sizeof PRESETS[0])

/* ------------------------------------------------------------------------
 * Вспомогательные функции
 * ------------------------------------------------------------------------ */

#if defined(__GNUC__)
__attribute__((format(printf, 3, 4)))
#endif
static void set_err(char *err, size_t n, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(err, n, fmt, ap);
    va_end(ap);
}

static void fmt_time(int64_t ts, bool seconds, char *buf, size_t n)
{
    time_t t = (time_t)ts;
    struct tm tmv;

    if (localtime_r(&t, &tmv) == NULL ||
        strftime(buf, n, seconds ? "%d.%m.%Y %H:%M:%S" : "%d.%m.%Y %H:%M", &tmv) == 0)
        snprintf(buf, n, "Invalid Time");
}

/* Два знака после точки; «-0.00» не показываем. */
static void fmt2(double v, char *buf, size_t n)
{
    snprintf(buf, n, "%.2f", v);
    if (strcmp(buf, "-0.00") == 0)
        snprintf(buf, n, "0.00");
}

/* Только целое неотрицательное число без лишних символов. */
static bool parse_epoch(const char *s, int64_t *out)
{
    char *end;
    long long v;

    if (s == NULL || !isdigit((unsigned char)s[0]))
        return false;
    errno = 0;
    v = strtoll(s, &end, 10);
    if (errno != 0 || *end != '\0')
        return false;
    *out = (int64_t)v;
    return true;
}

static bool local_midnight(time_t now, int64_t *out)
{
    struct tm tmv;
    time_t t;

    if (localtime_r(&now, &tmv) == NULL)
        return false;
    tmv.tm_hour = 0;
    tmv.tm_min = 0;
    tmv.tm_sec = 0;
    tmv.tm_isdst = -1;      /* пусть mktime сам определит летнее время */
    t = mktime(&tmv);
    if (t == (time_t)-1)
        return false;
    *out = (int64_t)t;
    return true;
}

/* ------------------------------------------------------------------------
 * Начало рабочего дня (режим workday)
 * ------------------------------------------------------------------------ */

/* Одно или две цифры; возвращает указатель за ними или NULL. */
static const char *parse_num2(const char *p, int *v)
{
    if (!isdigit((unsigned char)p[0]))
        return NULL;
    *v = p[0] - '0';
    p++;
    if (isdigit((unsigned char)p[0])) {
        *v = *v * 10 + (p[0] - '0');
        p++;
    }
    return p;
}

/* "HH:MM" или "HH:MM:SS" -> секунды от полуночи. */
static bool parse_hhmm(const char *s, int *seconds)
{
    int h, m, sec = 0;
    const char *p = parse_num2(s, &h);

    if (p == NULL || p[0] != ':')
        return false;
    p = parse_num2(p + 1, &m);
    if (p == NULL)
        return false;
    if (p[0] == ':') {
        p = parse_num2(p + 1, &sec);
        if (p == NULL)
            return false;
    }
    if (p[0] != '\0' || h > 23 || m > 59 || sec > 59)
        return false;
    *seconds = h * 3600 + m * 60 + sec;
    return true;
}

static char *trim(char *s)
{
    char *end;

    while (isspace((unsigned char)*s))
        s++;
    end = s + strlen(s);
    while (end > s && isspace((unsigned char)end[-1]))
        *--end = '\0';
    return s;
}

/*
 * Читает параметр workday_start из раздела [general] файла настроек weather-mail
 * (формат INI: "ключ = значение", комментарии с '#' или ';').
 * Нет файла (при стандартном пути) или нет параметра - берётся 06:00.
 * Файл содержит пароли, поэтому из него разбирается только этот один параметр.
 */
static bool read_workday_start(const char *path, bool must_exist, int *seconds,
                               char *err, size_t errlen)
{
    char line[1024], value[64] = "";
    bool in_general = false, found = false;
    FILE *f = fopen(path, "r");

    *seconds = DEFAULT_WORKDAY_SEC;
    if (f == NULL) {
        if (errno == ENOENT && !must_exist)
            return true;
        snprintf(err, errlen, "не удалось открыть файл настроек %s: %s", path, strerror(errno));
        return false;
    }

    while (fgets(line, sizeof line, f) != NULL) {
        size_t len = strlen(line);
        char *s, *sep;

        if (len > 0 && line[len - 1] != '\n' && !feof(f)) {   /* слишком длинная строка: хвост пропускаем */
            int c;
            while ((c = getc(f)) != EOF && c != '\n')
                ;
        }
        if (isspace((unsigned char)line[0]))                  /* продолжение значения или отступ */
            continue;
        s = trim(line);
        if (*s == '\0' || *s == '#' || *s == ';')
            continue;
        if (*s == '[') {
            char *e = strchr(s, ']');
            in_general = (e != NULL && e - s - 1 == 7 && strncmp(s + 1, "general", 7) == 0);
            continue;
        }
        if (!in_general || (sep = strpbrk(s, "=:")) == NULL)
            continue;
        *sep = '\0';
        if (strcasecmp(trim(s), "workday_start") == 0) {
            snprintf(value, sizeof value, "%s", trim(sep + 1));
            found = true;
        }
    }
    if (ferror(f)) {
        snprintf(err, errlen, "ошибка чтения файла настроек %s: %s", path, strerror(errno));
        fclose(f);
        return false;
    }
    fclose(f);

    if (found && !parse_hhmm(value, seconds)) {
        snprintf(err, errlen, "параметр workday_start в %s: ожидается HH:MM или HH:MM:SS, получено \"%s\"",
                 path, value);
        return false;
    }
    return true;
}

/* Начало рабочего дня: сегодня в заданное время, а если оно ещё не наступило - вчера. */
static bool workday_start(time_t now, int seconds, int64_t *out)
{
    struct tm tmv;
    time_t t;

    for (int back = 0; back < 2; back++) {
        if (localtime_r(&now, &tmv) == NULL)
            return false;
        tmv.tm_mday -= back;
        tmv.tm_hour = seconds / 3600;
        tmv.tm_min = seconds / 60 % 60;
        tmv.tm_sec = seconds % 60;
        tmv.tm_isdst = -1;
        t = mktime(&tmv);
        if (t == (time_t)-1)
            return false;
        if (t <= now) {
            *out = (int64_t)t;
            return true;
        }
    }
    return false;
}

/* ------------------------------------------------------------------------
 * Работа с базой: один агрегатный запрос, память не зависит от размера периода
 * ------------------------------------------------------------------------ */

static bool build_sql(char *sql, size_t n)
{
    size_t len;
    int w;

    w = snprintf(sql, n, "SELECT COUNT(*), MIN(ts), MAX(ts)");
    if (w < 0 || (size_t)w >= n)
        return false;
    len = (size_t)w;

    for (size_t i = 0; i < NSENSORS; i++) {
        w = snprintf(sql + len, n - len, ", COUNT(v%zu), AVG(v%zu), MIN(v%zu), MAX(v%zu)", i, i, i, i);
        if (w < 0 || (size_t)w >= n - len)
            return false;
        len += (size_t)w;
    }

    /* Во внутреннем запросе значение берётся, только если это число
     * (не NULL, не текст) и оно конечное (не бесконечность).
     * LIMIT -1 (без ограничения) не даёт SQLite «вклеить» подзапрос во внешний:
     * иначе фильтр вычисляется заново для каждой из четырёх агрегатных функций
     * (COUNT, AVG, MIN, MAX), и запрос работает почти вдвое медленнее. */
    w = snprintf(sql + len, n - len, " FROM (SELECT \"Timestamp\" AS ts");
    if (w < 0 || (size_t)w >= n - len)
        return false;
    len += (size_t)w;

    for (size_t i = 0; i < NSENSORS; i++) {
        const char *c = SENSORS[i].column;
        w = snprintf(sql + len, n - len,
                     ", CASE WHEN typeof(\"%s\") IN ('real','integer') "
                     "AND \"%s\" BETWEEN -1e300 AND 1e300 THEN \"%s\" END AS v%zu",
                     c, c, c, i);
        if (w < 0 || (size_t)w >= n - len)
            return false;
        len += (size_t)w;
    }

    w = snprintf(sql + len, n - len,
                 " FROM \"Sensors data\" WHERE \"Timestamp\" BETWEEN ?1 AND ?2 LIMIT -1)");
    return w >= 0 && (size_t)w < n - len;
}

static bool fetch_stats(const char *db_path, int64_t start, int64_t end,
                        Result *res, char *err, size_t errsz)
{
    char sql[4096];
    sqlite3 *db = NULL;
    sqlite3_stmt *st = NULL;
    bool ok = false;
    int rc;

    memset(res, 0, sizeof *res);

    if (!build_sql(sql, sizeof sql)) {
        set_err(err, errsz, "внутренняя ошибка: слишком длинный SQL-запрос");
        return false;
    }

    /* Только чтение: ошибочный путь не создаст пустой файл базы. */
    rc = sqlite3_open_v2(db_path, &db, SQLITE_OPEN_READONLY, NULL);
    if (rc != SQLITE_OK) {
        set_err(err, errsz, "не удалось открыть базу данных %s: %s",
                db_path, db ? sqlite3_errmsg(db) : sqlite3_errstr(rc));
        goto done;
    }
    sqlite3_busy_timeout(db, BUSY_TIMEOUT_MS);

    rc = sqlite3_prepare_v2(db, sql, -1, &st, NULL);
    if (rc != SQLITE_OK) {
        set_err(err, errsz, "ошибка SQL: %s", sqlite3_errmsg(db));
        goto done;
    }
    sqlite3_bind_int64(st, 1, start);
    sqlite3_bind_int64(st, 2, end);

    rc = sqlite3_step(st);
    if (rc != SQLITE_ROW) {
        set_err(err, errsz, "ошибка чтения базы данных: %s", sqlite3_errmsg(db));
        goto done;
    }

    res->rows = sqlite3_column_int64(st, 0);
    if (res->rows > 0 && sqlite3_column_type(st, 1) != SQLITE_NULL &&
        sqlite3_column_type(st, 2) != SQLITE_NULL) {
        res->has_range = true;
        res->first_ts = sqlite3_column_int64(st, 1);
        res->last_ts = sqlite3_column_int64(st, 2);
    }
    for (size_t i = 0; i < NSENSORS; i++) {
        int base = 3 + (int)i * 4;
        Stat *s = &res->stats[i];

        s->count = sqlite3_column_int64(st, base);
        if (s->count > 0) {
            s->avg = sqlite3_column_double(st, base + 1);
            s->min = sqlite3_column_double(st, base + 2);
            s->max = sqlite3_column_double(st, base + 3);
        }
    }
    ok = true;

done:
    sqlite3_finalize(st);
    sqlite3_close(db);
    return ok;
}

/* ------------------------------------------------------------------------
 * Отчёты
 * ------------------------------------------------------------------------ */

/* Покрытие данными: сколько записей получено от ожидаемого за период
 * (станция присылает запись раз в STATION_CYCLE_SEC секунд). Строка выводится,
 * только если данных заметно не хватает, например станция была выключена.
 * На расчёт средних, минимумов и максимумов это не влияет. */
static void write_coverage(FILE *f, const Period *p, const Result *r)
{
    double expected = (double)(p->end - p->start) / STATION_CYCLE_SEC;
    double pct;
    char buf[32];

    if (expected <= 0.0)
        return;
    pct = 100.0 * (double)r->rows / expected;
    if (pct > 100.0)
        pct = 100.0;
    snprintf(buf, sizeof buf, "%.2f", pct);
    if (strtod(buf, NULL) < COVERAGE_SHOW_BELOW)    /* сравниваем с тем, что увидит читатель */
        fprintf(f, "Покрытие данными: %s%%\n", buf);
}

static void write_simple(FILE *f, const Period *p, const Result *r, int64_t now)
{
    char a[64], b[64];

    fputs("      Статистика по погоде\n"
          "=================================\n", f);
    fprintf(f, "Расчет для периода:\n  %s\n", p->description);
    fputs("---------------------------------\n"
          "Диапазон данных:\n", f);
    if (r->has_range) {
        fmt_time(r->first_ts, false, a, sizeof a);
        fmt_time(r->last_ts, false, b, sizeof b);
        fprintf(f, "  с   %s\n  по  %s\n", a, b);
    } else {
        fputs("  Данные отсутствуют в запрошенном диапазоне.\n", f);
    }
    write_coverage(f, p, r);
    fputs("---------------------------------\n", f);
    fmt_time(now, true, a, sizeof a);
    fprintf(f, "Время генерации:\n  %s\n", a);
    fputs("=================================\n\n", f);

    for (size_t i = 0; i < NSENSORS; i++) {
        const Sensor *s = &SENSORS[i];
        const Stat *st = &r->stats[i];

        fprintf(f, "%s:\n", s->short_name);
        if (st->count > 0) {
            char avg[64], mn[64], mx[64];

            fmt2(st->avg, avg, sizeof avg);
            fmt2(st->min, mn, sizeof mn);
            fmt2(st->max, mx, sizeof mx);
            if (s->neuter)
                fprintf(f, "  Среднее:      %s %s\n  Минимальное:  %s %s\n  Максимальное: %s %s\n",
                        avg, s->unit, mn, s->unit, mx, s->unit);
            else
                fprintf(f, "  Средняя:      %s %s\n  Минимальная:  %s %s\n  Максимальная: %s %s\n",
                        avg, s->unit, mn, s->unit, mx, s->unit);
        } else {
            fputs("  Данные отсутствуют.\n", f);
        }
        fputc('\n', f);
    }
}

static void write_detailed(FILE *f, const Period *p, const Result *r, int64_t now)
{
    char a[64], b[64];

    fputs("Отчет о погодных данных\n"
          "======================\n\n", f);
    fmt_time(p->start, true, a, sizeof a);
    fmt_time(p->end, true, b, sizeof b);
    fprintf(f, "Запрошенный период: %s\n  Начало: %s (%lld)\n  Окончание: %s (%lld)\n\n",
            p->description, a, (long long)p->start, b, (long long)p->end);

    fputs("Реальный диапазон данных:\n", f);
    if (r->has_range) {
        fmt_time(r->first_ts, true, a, sizeof a);
        fmt_time(r->last_ts, true, b, sizeof b);
        fprintf(f, "  Начало: %s (%lld)\n  Окончание: %s (%lld)\n",
                a, (long long)r->first_ts, b, (long long)r->last_ts);
    } else {
        fputs("  Данные отсутствуют в запрошенном диапазоне.\n", f);
    }
    write_coverage(f, p, r);
    fputs("----------------------------------------------------------------\n\n", f);

    for (size_t i = 0; i < NSENSORS; i++) {
        const Stat *st = &r->stats[i];

        fprintf(f, "%s:\n", SENSORS[i].full_name);
        if (st->count > 0) {
            char avg[64], mn[64], mx[64];

            fmt2(st->avg, avg, sizeof avg);
            fmt2(st->min, mn, sizeof mn);
            fmt2(st->max, mx, sizeof mx);
            fprintf(f, "  Количество записей: %lld\n  Среднее значение: %s\n"
                       "  Минимальное значение: %s\n  Максимальное значение: %s\n",
                    (long long)st->count, avg, mn, mx);
        } else {
            fputs("  Данные отсутствуют.\n", f);
        }
        fputc('\n', f);
    }

    fmt_time(now, true, a, sizeof a);
    fputs("----------------------------------------------------------------\n", f);
    fprintf(f, "Отчет сгенерирован: %s\n", a);
}

static void write_report(FILE *f, bool detailed, const Period *p,
                         const Result *r, int64_t now)
{
    if (detailed)
        write_detailed(f, p, r, now);
    else
        write_simple(f, p, r, now);
}

/* Отчёт пишется во временный файл рядом с целевым и переименовывается:
 * читатель никогда не увидит недописанный отчёт, а при ошибке (например,
 * кончилось место) прежний файл остаётся нетронутым. */
static bool save_report(const char *path, bool detailed, const Period *p,
                        const Result *r, int64_t now, char *err, size_t errsz)
{
    char tmp[PATH_MAX];
    int n, fd;
    mode_t um;
    FILE *f;

    n = snprintf(tmp, sizeof tmp, "%s.tmp.XXXXXX", path);
    if (n < 0 || (size_t)n >= sizeof tmp) {
        set_err(err, errsz, "слишком длинный путь к файлу отчёта");
        return false;
    }
    fd = mkstemp(tmp);
    if (fd < 0) {
        set_err(err, errsz, "не удалось создать файл отчёта %s: %s", path, strerror(errno));
        return false;
    }
    um = umask(0);
    umask(um);
    (void)fchmod(fd, (mode_t)(0666 & ~um));    /* как у обычного файла, а не 0600 */

    f = fdopen(fd, "w");
    if (f == NULL) {
        set_err(err, errsz, "не удалось открыть файл отчёта: %s", strerror(errno));
        close(fd);
        unlink(tmp);
        return false;
    }
    write_report(f, detailed, p, r, now);
    if (fflush(f) != 0 || ferror(f)) {
        set_err(err, errsz, "ошибка записи отчёта %s: %s", path, strerror(errno));
        fclose(f);
        unlink(tmp);
        return false;
    }
    if (fclose(f) != 0) {
        set_err(err, errsz, "ошибка записи отчёта %s: %s", path, strerror(errno));
        unlink(tmp);
        return false;
    }
    if (rename(tmp, path) != 0) {
        set_err(err, errsz, "не удалось сохранить отчёт %s: %s", path, strerror(errno));
        unlink(tmp);
        return false;
    }
    return true;
}

/* ------------------------------------------------------------------------
 * Командная строка
 * ------------------------------------------------------------------------ */

static void usage(FILE *out, const char *prog)
{
    fprintf(out,
        "Использование: %s <режим> [опции] [<путь_к_бд> [<путь_к_отчёту>]]\n"
        "\n"
        "Режимы:\n"
        "  1h                      последний 1 час\n"
        "  24h                     последние сутки\n"
        "  today                   с начала текущих суток\n"
        "  workday                 с начала рабочего дня (workday_start из файла настроек, по умолчанию 06:00)\n"
        "  7d                      последние 7 дней\n"
        "  31d                     последний месяц (31 день)\n"
        "  range <начало> <конец>  указанный диапазон (Epoch Time, секунды)\n"
        "  from <начало>           с указанного времени до настоящего момента (Epoch Time)\n"
        "\n"
        "Опции (можно указывать в любом месте):\n"
        "  -D, --detailed          детализированный отчёт (по умолчанию упрощённый)\n"
        "  -v, --verbose           дополнительно вывести отчёт на экран\n"
        "  -c, --config <файл>     файл настроек weather-mail (по умолчанию " DEFAULT_CONFIG ")\n"
        "  -h, --help              эта справка\n"
        "      --version           версия программы\n"
        "  --                      дальше идут только пути (если путь начинается с '-')\n"
        "\n"
        "Пути по умолчанию:\n"
        "  БД:     " DEFAULT_DB "\n"
        "  Отчёт:  " DEFAULT_REPORT "\n"
        "\n"
        "Коды возврата: 0 - успех, 1 - ошибка выполнения, 2 - неверные аргументы.\n"
        "\n"
        "Примеры:\n"
        "  %s 24h\n"
        "  %s 24h -D\n"
        "  %s range 1704067200 1704153600 /home/user/db.db /home/user/report.txt\n"
        "  %s from 1758106037 -D /home/user/db.db /home/user/report.txt\n",
        prog, prog, prog, prog, prog);
}

static int usage_error(const char *prog, const char *msg)
{
    fprintf(stderr, "Ошибка: %s\nСправка: %s --help\n", msg, prog);
    return RC_USAGE;
}

int main(int argc, char **argv)
{
    const char *prog = (argc > 0 && argv[0] != NULL) ? argv[0] : "weather-reporter";
    const char *pos[MAX_POSITIONAL];
    const char *db_path = DEFAULT_DB, *report_path = DEFAULT_REPORT;
    const Preset *preset = NULL;
    const char *config_path = DEFAULT_CONFIG;
    static char workday_desc[64];
    bool config_given = false;
    bool detailed = false, verbose = false, opts_done = false;
    int npos = 0, idx = 1;
    char err[ERRLEN];
    Period period;
    Result res;
    time_t now;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];

        if (!opts_done && strcmp(a, "--") == 0) {
            opts_done = true;
        } else if (!opts_done && a[0] == '-' && a[1] != '\0') {
            if (strcmp(a, "-D") == 0 || strcmp(a, "--detailed") == 0) {
                detailed = true;
            } else if (strcmp(a, "-v") == 0 || strcmp(a, "--verbose") == 0) {
                verbose = true;
            } else if (strcmp(a, "-c") == 0 || strcmp(a, "--config") == 0) {
                if (++i >= argc)
                    return usage_error(prog, "после -c/--config нужно указать файл настроек");
                config_path = argv[i];
                config_given = true;
            } else if (strcmp(a, "-h") == 0 || strcmp(a, "--help") == 0) {
                usage(stdout, prog);
                return RC_OK;
            } else if (strcmp(a, "--version") == 0) {
                printf("weather-reporter %s\n", VERSION);
                return RC_OK;
            } else {
                snprintf(err, sizeof err, "неизвестная опция: %s", a);
                return usage_error(prog, err);
            }
        } else {
            if (npos == MAX_POSITIONAL)
                return usage_error(prog, "слишком много аргументов");
            pos[npos++] = a;
        }
    }
    if (npos == 0) {
        usage(stderr, prog);
        return RC_USAGE;
    }

    now = time(NULL);
    period.end = (int64_t)now;

    for (size_t i = 0; i < NPRESETS; i++)
        if (strcmp(pos[0], PRESETS[i].name) == 0)
            preset = &PRESETS[i];

    if (preset != NULL) {
        period.description = preset->description;
        if (preset->since_midnight) {
            if (!local_midnight(now, &period.start)) {
                fprintf(stderr, "Ошибка: не удалось определить начало текущих суток\n");
                return RC_RUNTIME;
            }
        } else {
            period.start = (int64_t)now - preset->seconds;
        }
    } else if (strcmp(pos[0], "workday") == 0) {
        int sec;

        if (!read_workday_start(config_path, config_given, &sec, err, sizeof err)) {
            fprintf(stderr, "Ошибка: %s\n", err);
            return RC_RUNTIME;
        }
        if (!workday_start(now, sec, &period.start)) {
            fprintf(stderr, "Ошибка: не удалось определить начало рабочего дня\n");
            return RC_RUNTIME;
        }
        if (sec % 60 != 0)
            snprintf(workday_desc, sizeof workday_desc, "С начала рабочего дня (%02d:%02d:%02d)",
                     sec / 3600, sec / 60 % 60, sec % 60);
        else
            snprintf(workday_desc, sizeof workday_desc, "С начала рабочего дня (%02d:%02d)",
                     sec / 3600, sec / 60 % 60);
        period.description = workday_desc;
    } else if (strcmp(pos[0], "range") == 0) {
        if (npos < 3 || !parse_epoch(pos[1], &period.start) || !parse_epoch(pos[2], &period.end))
            return usage_error(prog, "режим range требует два числа (Epoch Time в секундах): range <начало> <конец>");
        if (period.start >= period.end)
            return usage_error(prog, "время начала должно быть меньше времени окончания");
        period.description = "Указанный диапазон времени";
        idx = 3;
    } else if (strcmp(pos[0], "from") == 0) {
        if (npos < 2 || !parse_epoch(pos[1], &period.start))
            return usage_error(prog, "режим from требует число (Epoch Time в секундах): from <начало>");
        if (period.start >= period.end)
            return usage_error(prog, "время начала должно быть меньше текущего времени");
        period.description = "С указанного времени до настоящего момента";
        idx = 2;
    } else {
        snprintf(err, sizeof err, "неизвестный режим: %s", pos[0]);
        return usage_error(prog, err);
    }

    if (npos > idx)
        db_path = pos[idx];
    if (npos > idx + 1)
        report_path = pos[idx + 1];
    if (npos > idx + 2)
        return usage_error(prog, "лишние аргументы после путей");

    if (!fetch_stats(db_path, period.start, period.end, &res, err, sizeof err) ||
        !save_report(report_path, detailed, &period, &res, (int64_t)now, err, sizeof err)) {
        fprintf(stderr, "Ошибка: %s\n", err);
        return RC_RUNTIME;
    }

    if (res.rows == 0)
        fprintf(stderr, "Предупреждение: в заданном диапазоне нет данных\n");
    printf("Отчёт сохранён: %s (записей: %lld)\n", report_path, (long long)res.rows);
    if (verbose) {
        putchar('\n');
        write_report(stdout, detailed, &period, &res, (int64_t)now);
    }
    return RC_OK;
}
