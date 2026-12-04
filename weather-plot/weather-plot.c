/*
 * Program:   weather-plot
 * File:      weather-plot.c
 * Created:   2026-11-17
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * weather-plot - графики по данным погодной станции (PNG).
 *
 * Читает базу SQLite3 (только чтение) и рисует график выбранного датчика за
 * период: ось X - реальное время (на простоях станции линия обрывается),
 * линии среднего, минимума и максимума, подписи значений.  Режим "all" строит
 * все четыре графика за один проход по базе.
 *
 * Заменяет прежнюю программу weather_plot_from_db (C++, Matplot++ и gnuplot):
 * рисует напрямую через cairo, без внешних процессов и временных файлов.
 * Сборка: make (нужны компилятор C, libsqlite3-dev и libcairo2-dev).
 *
 * Коды возврата: 0 - успех, 1 - ошибка выполнения (БД, запись файла, нет данных),
 *                2 - неверные аргументы командной строки.
 */

#define _POSIX_C_SOURCE 200809L

#include <cairo.h>
#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <math.h>
#include <sqlite3.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define VERSION         "1.1.0"
#define DEFAULT_DB      "/weather_fs/weather_data.db"
#define DEFAULT_CONFIG  "/etc/weather-mail.conf"   /* отсюда берётся workday_start */
#define DEFAULT_WORKDAY_SEC (6 * 3600)             /* начало рабочего дня по умолчанию: 06:00 */
#define BUSY_TIMEOUT_MS 10000   /* сколько ждать, если базу в этот момент пишет станция */
#define GAP_SEC         600     /* пауза между записями длиннее этого - станция не работала */
#define FONT_FAMILY     "DejaVu Sans"
#define MAX_POSITIONAL  8
#define MAX_TICKS       128
#define WP_PI           3.14159265358979323846
#define ERRLEN          512

enum { RC_OK = 0, RC_RUNTIME = 1, RC_USAGE = 2 };

/* ------------------------------------------------------------------------
 * Описание датчиков: единственное место, где перечислены столбцы и подписи
 * ------------------------------------------------------------------------ */

typedef struct {
    const char *column;     /* столбец в таблице "Sensors data" (он же имя в командной строке) */
    const char *file;       /* имя файла в архиве */
    const char *title;      /* заголовок графика */
    const char *device;     /* датчик в квадратных скобках заголовка */
    const char *ylabel;     /* подпись оси Y */
    double      min_span;   /* минимальный размах оси Y: шум не должен выглядеть как перепад */
    bool        percent;    /* проценты: ось Y не выходит за 0..100 */
} Sensor;

static const Sensor SENSORS[] = {
    {"DS18B20_temp",           "temperature_ds18b20.png",      "Температура на улице",
     "DS18B20",       "Температура, °C",                  2.0,  false},
    {"BMP280_press",           "pressure_bmp280.png",          "Атмосферное давление",
     "BMP280",        "Атмосферное давление, мм рт. ст.", 2.0,  false},
    {"HTU21D_hum",             "humidity_htu21d.png",          "Влажность воздуха",
     "HTU21D",        "Влажность воздуха, %",             10.0, true},
    {"BMP280_HTU21D_avg_temp", "temperature_bmp280_htu21d.png", "Температура в помещении",
     "BMP280 HTU21D", "Температура, °C",                  2.0,  false},
};
#define NSENSORS (sizeof SENSORS / sizeof SENSORS[0])

/* ------------------------------------------------------------------------
 * Данные
 * ------------------------------------------------------------------------ */

typedef struct {
    int64_t *t;
    double  *v;
    size_t   n, cap;
} Series;

typedef struct {
    double mean, min, max;
} Stats;

typedef struct {
    int64_t start, end;     /* Epoch Time, секунды */
} Period;

static void series_free(Series *s)
{
    free(s->t);
    free(s->v);
    memset(s, 0, sizeof *s);
}

static bool series_add(Series *s, int64_t t, double v)
{
    if (s->n == s->cap) {
        size_t cap = s->cap ? s->cap * 2 : 1024;
        int64_t *nt = realloc(s->t, cap * sizeof *nt);
        double *nv;

        if (nt == NULL)
            return false;
        s->t = nt;
        nv = realloc(s->v, cap * sizeof *nv);
        if (nv == NULL)
            return false;
        s->v = nv;
        s->cap = cap;
    }
    s->t[s->n] = t;
    s->v[s->n] = v;
    s->n++;
    return true;
}

/* Один запрос на все датчики; значения не числа и бесконечности пропускаются по датчику. */
static bool fetch_series(const char *db_path, const Period *p, Series s[NSENSORS],
                         char *err, size_t errlen)
{
    sqlite3 *db = NULL;
    sqlite3_stmt *st = NULL;
    char sql[1024];
    size_t len;
    int rc;
    bool ok = false;

    len = (size_t)snprintf(sql, sizeof sql, "SELECT \"Timestamp\"");
    for (size_t i = 0; i < NSENSORS; i++)
        len += (size_t)snprintf(sql + len, sizeof sql - len,
            ", CASE WHEN typeof(\"%s\") IN ('real','integer') AND \"%s\" BETWEEN -1e300 AND 1e300 "
            "THEN \"%s\" END", SENSORS[i].column, SENSORS[i].column, SENSORS[i].column);
    snprintf(sql + len, sizeof sql - len,
             " FROM \"Sensors data\" WHERE \"Timestamp\" BETWEEN ?1 AND ?2 ORDER BY \"Timestamp\"");

    rc = sqlite3_open_v2(db_path, &db, SQLITE_OPEN_READONLY, NULL);
    if (rc != SQLITE_OK) {
        snprintf(err, errlen, "не удалось открыть базу данных %.200s: %s", db_path,
                 db != NULL ? sqlite3_errmsg(db) : sqlite3_errstr(rc));
        goto done;
    }
    sqlite3_busy_timeout(db, BUSY_TIMEOUT_MS);
    rc = sqlite3_prepare_v2(db, sql, -1, &st, NULL);
    if (rc != SQLITE_OK) {
        snprintf(err, errlen, "ошибка запроса к базе: %s", sqlite3_errmsg(db));
        goto done;
    }
    sqlite3_bind_int64(st, 1, p->start);
    sqlite3_bind_int64(st, 2, p->end);

    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        int64_t t = sqlite3_column_int64(st, 0);

        for (int i = 0; i < (int)NSENSORS; i++) {
            if (sqlite3_column_type(st, i + 1) == SQLITE_NULL)
                continue;
            if (!series_add(&s[i], t, sqlite3_column_double(st, i + 1))) {
                snprintf(err, errlen, "недостаточно памяти");
                goto done;
            }
        }
    }
    if (rc != SQLITE_DONE) {
        snprintf(err, errlen, "ошибка чтения базы: %s", sqlite3_errmsg(db));
        goto done;
    }
    ok = true;
done:
    sqlite3_finalize(st);
    sqlite3_close(db);
    return ok;
}

/* Среднее арифметическое по записям (как в weather-reporter), сумма с компенсацией ошибки. */
static Stats calc_stats(const Series *s)
{
    Stats r;
    double sum = 0.0, comp = 0.0;

    r.min = r.max = s->v[0];
    for (size_t i = 0; i < s->n; i++) {
        double x = s->v[i], t = sum + x;

        comp += (fabs(sum) >= fabs(x)) ? (sum - t) + x : (x - t) + sum;
        sum = t;
        if (x < r.min) r.min = x;
        if (x > r.max) r.max = x;
    }
    r.mean = (sum + comp) / (double)s->n;
    return r;
}

/* ------------------------------------------------------------------------
 * Время и форматирование
 * ------------------------------------------------------------------------ */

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
    tmv.tm_hour = tmv.tm_min = tmv.tm_sec = 0;
    tmv.tm_isdst = -1;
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

/* Дата YYYY-MM-DD или DD.MM.YYYY -> начало и конец этих местных суток. */
static bool parse_day(const char *s, Period *p)
{
    int y, m, d, n = 0;
    struct tm tmv;
    time_t a, b;

    if (!(sscanf(s, "%4d-%2d-%2d%n", &y, &m, &d, &n) == 3 && s[n] == '\0') &&
        !(sscanf(s, "%2d.%2d.%4d%n", &d, &m, &y, &n) == 3 && s[n] == '\0'))
        return false;
    if (y < 1970 || y > 2200 || m < 1 || m > 12 || d < 1 || d > 31)
        return false;
    memset(&tmv, 0, sizeof tmv);
    tmv.tm_year = y - 1900;
    tmv.tm_mon = m - 1;
    tmv.tm_mday = d;
    tmv.tm_isdst = -1;
    a = mktime(&tmv);
    if (a == (time_t)-1 || tmv.tm_mday != d || tmv.tm_mon != m - 1)   /* 31.02 и т. п. */
        return false;
    tmv.tm_mday = d + 1;
    tmv.tm_isdst = -1;
    b = mktime(&tmv);
    if (b == (time_t)-1)
        return false;
    p->start = (int64_t)a;
    p->end = (int64_t)b;
    return true;
}

static void fmt_time(char *buf, size_t n, int64_t t, const char *fmt)
{
    struct tm tmv;
    time_t tt = (time_t)t;

    if (localtime_r(&tt, &tmv) == NULL || strftime(buf, n, fmt, &tmv) == 0)
        snprintf(buf, n, "?");
}

static void fmt2(char *buf, size_t n, double v)
{
    snprintf(buf, n, "%.2f", v);
    if (strcmp(buf, "-0.00") == 0)
        snprintf(buf, n, "0.00");
}

/* ------------------------------------------------------------------------
 * Оси
 * ------------------------------------------------------------------------ */

typedef struct {
    double x0, y0, x1, y1;   /* область графика в пикселях */
} Rect;

typedef struct {
    double lo, hi, step;
} YAxis;

typedef struct {
    int64_t t;
    char    l1[16], l2[16];  /* подпись и вторая строка (дата), если нужна */
} Tick;

/* Округление шага до 1, 2, 5 * 10^k. */
static double nice_step(double raw)
{
    double e = pow(10.0, floor(log10(raw)));
    double f = raw / e;

    return (f <= 1.5 ? 1.0 : f <= 3.5 ? 2.0 : f <= 7.5 ? 5.0 : 10.0) * e;
}

static void calc_yaxis(const Sensor *sn, const Stats *st, double plot_h, double fs, YAxis *ya)
{
    double lo = st->min, hi = st->max, span = hi - lo, pad, target;

    if (span < sn->min_span) {
        double c = (hi + lo) / 2.0;
        lo = c - sn->min_span / 2.0;
        hi = c + sn->min_span / 2.0;
        span = sn->min_span;
    }
    pad = span * 0.06;
    if (!sn->percent || st->min - pad >= 0.0)
        lo -= pad;
    else
        lo = 0.0;
    if (!sn->percent || st->max + pad <= 100.0)
        hi += pad;
    else
        hi = 100.0;
    if (sn->percent && st->min >= 0.0 && lo < 0.0) lo = 0.0;
    if (sn->percent && st->max <= 100.0 && hi > 100.0) hi = 100.0;

    target = plot_h / (fs * 3.2);
    if (target < 2.0) target = 2.0;
    ya->lo = lo;
    ya->hi = hi;
    ya->step = nice_step((hi - lo) / target);
}

static size_t y_ticks(const YAxis *ya, double *vals, size_t max)
{
    size_t n = 0;
    double i0 = ceil(ya->lo / ya->step - 1e-9);

    for (double i = i0; i * ya->step <= ya->hi + ya->step * 1e-9 && n < max; i += 1.0)
        vals[n++] = i * ya->step;
    return n;
}

static int y_decimals(double step)
{
    int d = step >= 1.0 ? 0 : (int)ceil(-log10(step) - 1e-9);
    return d < 0 ? 0 : d;
}

static const int64_t TICK_STEPS[] = {
    10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200
};
static const int DAY_STEPS[] = {1, 2, 3, 5, 7, 10, 14, 30, 60, 90, 180, 365};

/* Метки времени на круглых местных часах (или сутках), не чаще чем раз в min_px пикселей. */
static size_t make_ticks(int64_t start, int64_t end, double px_per_sec, double min_px,
                         Tick *out, size_t max)
{
    int64_t step = 0;
    size_t n = 0;
    struct tm base;
    time_t st = (time_t)start;
    bool multiday;
    char prev_date[16] = "", date[16], endday[16], startday[16];

    for (size_t i = 0; i < sizeof TICK_STEPS / sizeof TICK_STEPS[0] && step == 0; i++)
        if ((double)TICK_STEPS[i] * px_per_sec >= min_px)
            step = TICK_STEPS[i];
    for (size_t i = 0; i < sizeof DAY_STEPS / sizeof DAY_STEPS[0] && step == 0; i++)
        if ((double)DAY_STEPS[i] * 86400.0 * px_per_sec >= min_px)
            step = (int64_t)DAY_STEPS[i] * 86400;
    if (step == 0)
        step = 365LL * 86400;

    if (localtime_r(&st, &base) == NULL)
        return 0;
    base.tm_hour = base.tm_min = base.tm_sec = 0;

    if (step < 86400) {
        for (int day = 0; n < max; day++) {
            bool past_end = false;

            for (int64_t sec = 0; sec < 86400 && n < max; sec += step) {
                struct tm d = base;
                time_t t;

                d.tm_mday += day;
                d.tm_hour = (int)(sec / 3600);
                d.tm_min = (int)(sec / 60 % 60);
                d.tm_sec = (int)(sec % 60);
                d.tm_isdst = -1;
                t = mktime(&d);
                if (t == (time_t)-1 || (int64_t)t >= end) {
                    past_end = true;
                    break;
                }
                if ((int64_t)t >= start)
                    out[n++].t = (int64_t)t;
            }
            if (past_end)
                break;
        }
    } else {
        int days = (int)(step / 86400);

        for (int k = 0; n < max; k++) {
            struct tm d = base;
            time_t t;

            d.tm_mday += k * days;
            d.tm_isdst = -1;
            t = mktime(&d);
            if (t == (time_t)-1 || (int64_t)t >= end)
                break;
            if ((int64_t)t >= start)
                out[n++].t = (int64_t)t;
        }
    }

    fmt_time(startday, sizeof startday, start, "%d.%m.%Y");
    fmt_time(endday, sizeof endday, end - 1, "%d.%m.%Y");
    multiday = strcmp(startday, endday) != 0;
    for (size_t i = 0; i < n; i++) {
        out[i].l2[0] = '\0';
        if (step < 60)
            fmt_time(out[i].l1, sizeof out[i].l1, out[i].t, "%H:%M:%S");
        else if (step < 86400)
            fmt_time(out[i].l1, sizeof out[i].l1, out[i].t, "%H:%M");
        else if (step < 30LL * 86400)
            fmt_time(out[i].l1, sizeof out[i].l1, out[i].t, "%d.%m");
        else
            fmt_time(out[i].l1, sizeof out[i].l1, out[i].t, "%d.%m.%y");
        if (step < 86400 && multiday) {      /* дата - при первой метке и при смене суток */
            fmt_time(date, sizeof date, out[i].t, "%d.%m");
            if (strcmp(date, prev_date) != 0)
                snprintf(out[i].l2, sizeof out[i].l2, "%s", date);
            snprintf(prev_date, sizeof prev_date, "%s", date);
        }
    }
    return n;
}

/* ------------------------------------------------------------------------
 * Рисование
 * ------------------------------------------------------------------------ */

typedef struct { double r, g, b; } Color;

static const Color C_DATA = {0.12, 0.31, 0.61};
static const Color C_MEAN = {0.84, 0.15, 0.16};
static const Color C_MIN  = {0.04, 0.54, 0.54};
static const Color C_MAX  = {0.85, 0.51, 0.00};
static const Color C_GRID = {0.86, 0.86, 0.86};
static const Color C_GAP  = {0.93, 0.93, 0.93};
static const Color C_TEXT = {0.15, 0.15, 0.15};
static const Color C_FRAME = {0.45, 0.45, 0.45};

static void set_color(cairo_t *cr, Color c)
{
    cairo_set_source_rgb(cr, c.r, c.g, c.b);
}

/* Гарнитуры создаются один раз на запуск: подбор шрифта через fontconfig - дорогая операция. */
static cairo_font_face_t *g_face[2];

static void set_font(cairo_t *cr, double size, bool bold)
{
    if (g_face[bold] == NULL)
        g_face[bold] = cairo_toy_font_face_create(FONT_FAMILY, CAIRO_FONT_SLANT_NORMAL,
                           bold ? CAIRO_FONT_WEIGHT_BOLD : CAIRO_FONT_WEIGHT_NORMAL);
    cairo_set_font_face(cr, g_face[bold]);
    cairo_set_font_size(cr, size);
}

static void release_fonts(void)
{
    for (int i = 0; i < 2; i++) {
        cairo_font_face_destroy(g_face[i]);
        g_face[i] = NULL;
    }
    cairo_debug_reset_static_data();
}

static double text_width(cairo_t *cr, const char *s)
{
    cairo_text_extents_t e;

    cairo_text_extents(cr, s, &e);
    return e.x_advance;
}

static void pick_size(int64_t span, int *w, int *h)
{
    if (span <= 3 * 3600)           *w = 1200;
    else if (span <= 36 * 3600)     *w = 1600;
    else if (span <= 9 * 86400)     *w = 1900;
    else                            *w = 2200;
    *h = *w / 2;
}

/* Линия по сегменту данных без разрывов; на каждый столбец пикселей - не больше 4 точек
 * (первая, минимум, максимум, последняя), картинка не меняется, а работы в разы меньше. */
static int cmp_size(const void *a, const void *b)
{
    size_t x = *(const size_t *)a, y = *(const size_t *)b;

    return (x > y) - (x < y);
}

typedef struct {
    int64_t start;
    double  x0, kx;          /* x = x0 + (t - start) * kx */
    double  y1, ky, ylo;     /* y = y1 - (v - ylo) * ky */
} Map;

static double map_x(const Map *m, int64_t t) { return m->x0 + (double)(t - m->start) * m->kx; }
static double map_y(const Map *m, double v)  { return m->y1 - (v - m->ylo) * m->ky; }

static void emit_bucket(cairo_t *cr, const Map *m, const Series *s, size_t first, size_t last,
                        size_t imin, size_t imax, bool *started)
{
    size_t idx[4] = {first, imin, imax, last}, u[4];
    size_t nu = 0;

    qsort(idx, 4, sizeof idx[0], cmp_size);
    for (size_t i = 0; i < 4; i++)
        if (i == 0 || idx[i] != idx[i - 1])
            u[nu++] = idx[i];
    for (size_t i = 0; i < nu; i++) {
        double x = map_x(m, s->t[u[i]]), y = map_y(m, s->v[u[i]]);

        if (!*started) {
            cairo_move_to(cr, x, y);
            *started = true;
        } else {
            cairo_line_to(cr, x, y);
        }
    }
}

static void draw_segment(cairo_t *cr, const Map *m, const Series *s, size_t a, size_t b, double sc)
{
    bool started = false;
    long cur = 0;
    size_t first = 0, last = 0, imin = 0, imax = 0;
    bool have = false;

    if (a == b) {                                    /* одиночная точка между разрывами */
        cairo_arc(cr, map_x(m, s->t[a]), map_y(m, s->v[a]), 2.4 * sc, 0, 2 * WP_PI);
        cairo_fill(cr);
        return;
    }
    for (size_t k = a; k <= b; k++) {
        long cx = (long)floor(map_x(m, s->t[k]));

        if (have && cx != cur) {
            emit_bucket(cr, m, s, first, last, imin, imax, &started);
            have = false;
        }
        if (!have) {
            cur = cx;
            first = last = imin = imax = k;
            have = true;
        } else {
            last = k;
            if (s->v[k] < s->v[imin]) imin = k;
            if (s->v[k] > s->v[imax]) imax = k;
        }
    }
    if (have)
        emit_bucket(cr, m, s, first, last, imin, imax, &started);
    cairo_stroke(cr);
}

typedef struct {
    const char *label;
    Color       color;
    int         kind;       /* 0 - штриховая линия среднего, 1 - минимум, 2 - максимум, 3 - нет данных */
    double      w;
} LegendItem;

static void set_dash(cairo_t *cr, int kind, double sc)
{
    double mean[] = {10 * sc, 6 * sc};
    double mm[] = {12 * sc, 4 * sc, 2 * sc, 4 * sc};

    if (kind == 0)
        cairo_set_dash(cr, mean, 2, 0);
    else if (kind == 1 || kind == 2)
        cairo_set_dash(cr, mm, 4, 0);
    else
        cairo_set_dash(cr, NULL, 0, 0);
}

static bool g_verbose;

static bool write_png(cairo_surface_t *surf, const char *path, char *err, size_t errlen);

/* Один график -> PNG. */
static bool render(const Sensor *sn, const Series *s, const Period *p, int64_t now,
                   const char *out, char *err, size_t errlen)
{
    Stats st = calc_stats(s);
    int W, H;
    double sc, fs, pad, lw;
    cairo_surface_t *surf;
    cairo_t *cr;
    cairo_font_extents_t fe;
    YAxis ya;
    double yt[MAX_TICKS];
    char ylab[MAX_TICKS][32];
    size_t nyt, nxt;
    Tick xt[MAX_TICKS];
    Rect pr;
    Map map;
    bool ok = false, two_line = false, any_gap = false;
    double left, right, top, bottom, maxw = 0.0, title_h, sub_h, row_h;
    int dec;
    char buf[160], sub[96], t1[32], t2[32], v_mean[32], v_min[32], v_max[32];
    LegendItem items[4];
    size_t nitems = 0, rows = 1;
    double lx;

    pick_size(p->end - p->start, &W, &H);
    sc = W / 1600.0;
    fs = 10.0 + W / 250.0;
    pad = 14.0 * sc;
    lw = 1.6 * sc;

    surf = cairo_image_surface_create(CAIRO_FORMAT_RGB24, W, H);
    cr = cairo_create(surf);
    if (cairo_status(cr) != CAIRO_STATUS_SUCCESS) {
        snprintf(err, errlen, "не удалось создать изображение %dx%d: %s", W, H,
                 cairo_status_to_string(cairo_status(cr)));
        goto done;
    }
    cairo_set_antialias(cr, CAIRO_ANTIALIAS_GRAY);
    cairo_set_source_rgb(cr, 1, 1, 1);
    cairo_paint(cr);

    /* ось Y и ширина подписей слева */
    calc_yaxis(sn, &st, H * 0.62, fs, &ya);
    nyt = y_ticks(&ya, yt, MAX_TICKS);
    dec = y_decimals(ya.step);
    set_font(cr, fs, false);
    cairo_font_extents(cr, &fe);
    for (size_t i = 0; i < nyt; i++) {
        double v = fabs(yt[i]) < ya.step * 1e-6 ? 0.0 : yt[i];

        snprintf(ylab[i], sizeof ylab[i], "%.*f", dec, v);
        if (text_width(cr, ylab[i]) > maxw)
            maxw = text_width(cr, ylab[i]);
    }
    left = pad + fe.height * 1.1 + 8 * sc + maxw + 8 * sc;
    right = pad;
    pr.x0 = left;
    pr.x1 = W - right;

    /* метки времени и нижнее поле */
    {
        double min_px = text_width(cr, "00:00") + 2.2 * fs;
        double pps = (pr.x1 - pr.x0) / (double)(p->end - p->start);

        nxt = make_ticks(p->start, p->end, pps, min_px, xt, MAX_TICKS);
    }
    for (size_t i = 0; i < nxt; i++)
        if (xt[i].l2[0] != '\0')
            two_line = true;
    bottom = pad + fe.height * (two_line ? 2.0 : 1.0) + 8 * sc;

    /* заголовок и легенда сверху */
    set_font(cr, fs * 1.3, true);
    cairo_font_extents(cr, &fe);
    title_h = fe.height;
    set_font(cr, fs, false);
    cairo_font_extents(cr, &fe);
    sub_h = fe.height;
    row_h = fe.height * 1.25;

    fmt2(v_mean, sizeof v_mean, st.mean);
    fmt2(v_min, sizeof v_min, st.min);
    fmt2(v_max, sizeof v_max, st.max);
    items[nitems++] = (LegendItem){"Среднее: ", C_MEAN, 0, 0};
    items[nitems++] = (LegendItem){"Минимум: ", C_MIN, 1, 0};
    items[nitems++] = (LegendItem){"Максимум: ", C_MAX, 2, 0};
    {   /* есть ли разрывы (нужен пункт легенды) */
        int64_t lim = p->end < now ? p->end : now;

        if (s->t[0] - p->start > GAP_SEC || lim - s->t[s->n - 1] > GAP_SEC)
            any_gap = true;
        for (size_t i = 1; i < s->n && !any_gap; i++)
            if (s->t[i] - s->t[i - 1] > GAP_SEC)
                any_gap = true;
    }
    if (any_gap)
        items[nitems++] = (LegendItem){"Нет данных", C_GAP, 3, 0};

    snprintf(buf, sizeof buf, "%s%s", items[0].label, v_mean);
    {
        const char *vals[3] = {v_mean, v_min, v_max};
        double x = 0.0, gapx = 22 * sc, sample = 28 * sc;

        for (size_t i = 0; i < nitems; i++) {
            if (i < 3)
                snprintf(buf, sizeof buf, "%s%s", items[i].label, vals[i]);
            else
                snprintf(buf, sizeof buf, "%s", items[i].label);
            items[i].w = sample + 6 * sc + text_width(cr, buf);
            if (x > 0.0 && x + items[i].w > pr.x1 - pr.x0) {
                rows++;
                x = 0.0;
            }
            x += items[i].w + gapx;
        }
    }
    top = pad + title_h * 1.15 + sub_h * 1.2 + row_h * (double)rows + 6 * sc;
    pr.y0 = top;
    pr.y1 = H - bottom;

    if (pr.x1 - pr.x0 < 50 || pr.y1 - pr.y0 < 50) {
        snprintf(err, errlen, "слишком маленькая область графика");
        goto done;
    }
    /* окончательная ось Y по реальной высоте */
    calc_yaxis(sn, &st, pr.y1 - pr.y0, fs, &ya);
    nyt = y_ticks(&ya, yt, MAX_TICKS);
    dec = y_decimals(ya.step);
    for (size_t i = 0; i < nyt; i++) {
        double v = fabs(yt[i]) < ya.step * 1e-6 ? 0.0 : yt[i];
        snprintf(ylab[i], sizeof ylab[i], "%.*f", dec, v);
        if (text_width(cr, ylab[i]) > maxw) {   /* подписи стали шире - сдвигаем поле */
            double extra = text_width(cr, ylab[i]) - maxw;
            maxw += extra;
            pr.x0 += extra;
        }
    }

    map.start = p->start;
    map.x0 = pr.x0;
    map.kx = (pr.x1 - pr.x0) / (double)(p->end - p->start);
    map.y1 = pr.y1;
    map.ky = (pr.y1 - pr.y0) / (ya.hi - ya.lo);
    map.ylo = ya.lo;

    if (g_verbose)
        fprintf(stderr, "%s: изображение %dx%d, область графика %.2f %.2f %.2f %.2f, ось Y %.6g..%.6g шаг %.6g\n",
                sn->column, W, H, pr.x0, pr.y0, pr.x1, pr.y1, ya.lo, ya.hi, ya.step);

    if (g_verbose) {
        fprintf(stderr, "%s: метки X (%zu):", sn->column, nxt);
        for (size_t i = 0; i < nxt; i++)
            fprintf(stderr, " %lld=%s%s%s", (long long)xt[i].t, xt[i].l1,
                    xt[i].l2[0] ? "/" : "", xt[i].l2);
        fprintf(stderr, "\n%s: метки Y (%zu):", sn->column, nyt);
        for (size_t i = 0; i < nyt; i++)
            fprintf(stderr, " %s", ylab[i]);
        fprintf(stderr, "\n");
    }

    /* разрывы: серая заливка */
    cairo_save(cr);
    cairo_rectangle(cr, pr.x0, pr.y0, pr.x1 - pr.x0, pr.y1 - pr.y0);
    cairo_clip(cr);
    set_color(cr, C_GAP);
    {
        int64_t lim = p->end < now ? p->end : now;

        if (s->t[0] - p->start > GAP_SEC) {
            cairo_rectangle(cr, pr.x0, pr.y0, map_x(&map, s->t[0]) - pr.x0, pr.y1 - pr.y0);
            cairo_fill(cr);
        }
        for (size_t i = 1; i < s->n; i++)
            if (s->t[i] - s->t[i - 1] > GAP_SEC) {
                double xa = map_x(&map, s->t[i - 1]), xb = map_x(&map, s->t[i]);
                cairo_rectangle(cr, xa, pr.y0, xb - xa, pr.y1 - pr.y0);
                cairo_fill(cr);
            }
        if (lim - s->t[s->n - 1] > GAP_SEC) {
            double xa = map_x(&map, s->t[s->n - 1]), xb = map_x(&map, lim);
            cairo_rectangle(cr, xa, pr.y0, xb - xa, pr.y1 - pr.y0);
            cairo_fill(cr);
        }
    }

    /* сетка */
    set_color(cr, C_GRID);
    cairo_set_line_width(cr, 1.0 * sc > 1.0 ? 1.0 * sc : 1.0);
    for (size_t i = 0; i < nyt; i++) {
        double y = floor(map_y(&map, yt[i])) + 0.5;
        cairo_move_to(cr, pr.x0, y);
        cairo_line_to(cr, pr.x1, y);
    }
    for (size_t i = 0; i < nxt; i++) {
        double x = floor(map_x(&map, xt[i].t)) + 0.5;
        cairo_move_to(cr, x, pr.y0);
        cairo_line_to(cr, x, pr.y1);
    }
    cairo_stroke(cr);

    /* среднее, минимум, максимум */
    cairo_set_line_width(cr, 1.8 * sc);
    {
        const double lv[3] = {st.mean, st.min, st.max};
        const Color lc[3] = {C_MEAN, C_MIN, C_MAX};

        for (int i = 0; i < 3; i++) {
            set_color(cr, lc[i]);
            set_dash(cr, i, sc);
            cairo_move_to(cr, pr.x0, map_y(&map, lv[i]));
            cairo_line_to(cr, pr.x1, map_y(&map, lv[i]));
            cairo_stroke(cr);
        }
        set_dash(cr, 3, sc);
    }

    /* данные: отдельные отрезки между разрывами */
    set_color(cr, C_DATA);
    cairo_set_line_width(cr, lw);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    for (size_t a = 0; a < s->n;) {
        size_t b = a;

        while (b + 1 < s->n && s->t[b + 1] - s->t[b] <= GAP_SEC)
            b++;
        draw_segment(cr, &map, s, a, b, sc);
        a = b + 1;
    }
    cairo_restore(cr);

    /* рамка */
    set_color(cr, C_FRAME);
    cairo_set_line_width(cr, 1.2 * sc > 1.0 ? 1.2 * sc : 1.0);
    cairo_rectangle(cr, pr.x0 + 0.5, pr.y0 + 0.5, pr.x1 - pr.x0 - 1, pr.y1 - pr.y0 - 1);
    cairo_stroke(cr);

    /* подписи осей */
    set_font(cr, fs, false);
    cairo_font_extents(cr, &fe);
    set_color(cr, C_TEXT);
    for (size_t i = 0; i < nyt; i++) {
        double y = map_y(&map, yt[i]);
        cairo_move_to(cr, pr.x0 - 8 * sc - text_width(cr, ylab[i]), y + (fe.ascent - fe.descent) / 2.0);
        cairo_show_text(cr, ylab[i]);
    }
    for (size_t i = 0; i < nxt; i++) {
        double x = map_x(&map, xt[i].t);
        double w1 = text_width(cr, xt[i].l1), tx = x - w1 / 2.0;

        if (tx < 2.0) tx = 2.0;
        if (tx + w1 > W - 2.0) tx = W - 2.0 - w1;
        cairo_move_to(cr, tx, pr.y1 + 6 * sc + fe.ascent);
        cairo_show_text(cr, xt[i].l1);
        if (xt[i].l2[0] != '\0') {
            double w2 = text_width(cr, xt[i].l2), tx2 = x - w2 / 2.0;

            if (tx2 < 2.0) tx2 = 2.0;
            if (tx2 + w2 > W - 2.0) tx2 = W - 2.0 - w2;
            cairo_move_to(cr, tx2, pr.y1 + 6 * sc + fe.ascent + fe.height);
            cairo_show_text(cr, xt[i].l2);
        }
    }
    /* подпись оси Y (вертикально) */
    cairo_save(cr);
    cairo_translate(cr, pad + fe.ascent, (pr.y0 + pr.y1) / 2.0 + text_width(cr, sn->ylabel) / 2.0);
    cairo_rotate(cr, -WP_PI / 2.0);
    cairo_move_to(cr, 0, 0);
    cairo_show_text(cr, sn->ylabel);
    cairo_restore(cr);

    /* заголовок */
    set_font(cr, fs * 1.3, true);
    cairo_font_extents(cr, &fe);
    snprintf(buf, sizeof buf, "%s [%s]", sn->title, sn->device);
    cairo_move_to(cr, pr.x0, pad + fe.ascent);
    cairo_show_text(cr, buf);
    set_font(cr, fs, false);
    cairo_font_extents(cr, &fe);
    fmt_time(t1, sizeof t1, p->start, "%d.%m.%Y %H:%M");
    fmt_time(t2, sizeof t2, p->end, "%d.%m.%Y %H:%M");
    snprintf(sub, sizeof sub, "%s - %s", t1, t2);
    cairo_move_to(cr, pr.x0, pad + title_h * 1.15 + fe.ascent);
    cairo_show_text(cr, sub);

    /* легенда */
    lx = 0.0;
    {
        const char *vals[3] = {v_mean, v_min, v_max};
        double y = pad + title_h * 1.15 + sub_h * 1.2 + row_h * 0.5, gapx = 22 * sc, sample = 28 * sc;

        for (size_t i = 0; i < nitems; i++) {
            if (lx > 0.0 && lx + items[i].w > pr.x1 - pr.x0) {
                lx = 0.0;
                y += row_h;
            }
            set_color(cr, items[i].color);
            if (items[i].kind == 3) {
                cairo_rectangle(cr, pr.x0 + lx, y - fe.ascent * 0.45, sample, fe.ascent * 0.9);
                cairo_fill_preserve(cr);
                set_color(cr, C_FRAME);
                cairo_set_line_width(cr, 1.0);
                cairo_stroke(cr);
            } else {
                cairo_set_line_width(cr, 1.8 * sc);
                set_dash(cr, items[i].kind, sc);
                cairo_move_to(cr, pr.x0 + lx, y);
                cairo_line_to(cr, pr.x0 + lx + sample, y);
                cairo_stroke(cr);
                set_dash(cr, 3, sc);
            }
            set_color(cr, C_TEXT);
            if (i < 3)
                snprintf(buf, sizeof buf, "%s%s", items[i].label, vals[i]);
            else
                snprintf(buf, sizeof buf, "%s", items[i].label);
            cairo_move_to(cr, pr.x0 + lx + sample + 6 * sc, y + (fe.ascent - fe.descent) / 2.0);
            cairo_show_text(cr, buf);
            lx += items[i].w + gapx;
        }
    }

    if (cairo_status(cr) != CAIRO_STATUS_SUCCESS) {
        snprintf(err, errlen, "ошибка рисования: %s", cairo_status_to_string(cairo_status(cr)));
        goto done;
    }
    ok = write_png(surf, out, err, errlen);
done:
    cairo_destroy(cr);
    cairo_surface_destroy(surf);
    return ok;
}

/* ------------------------------------------------------------------------
 * Запись PNG: во временный файл рядом, затем rename (старый файл не портится при сбое)
 * ------------------------------------------------------------------------ */

typedef struct {
    int fd;
    int err;
} Sink;

static cairo_status_t png_sink(void *closure, const unsigned char *data, unsigned int len)
{
    Sink *s = closure;

    while (len > 0) {
        ssize_t w = write(s->fd, data, len);

        if (w < 0) {
            if (errno == EINTR)
                continue;
            s->err = errno;
            return CAIRO_STATUS_WRITE_ERROR;
        }
        data += w;
        len -= (unsigned int)w;
    }
    return CAIRO_STATUS_SUCCESS;
}

static bool write_png(cairo_surface_t *surf, const char *path, char *err, size_t errlen)
{
    char tmp[PATH_MAX];
    Sink sink;
    mode_t um;
    cairo_status_t cs;
    int fd;

    if (snprintf(tmp, sizeof tmp, "%s.tmpXXXXXX", path) >= (int)sizeof tmp) {
        snprintf(err, errlen, "слишком длинный путь: %.200s", path);
        return false;
    }
    fd = mkstemp(tmp);
    if (fd < 0) {
        snprintf(err, errlen, "не удалось создать файл рядом с %.200s: %s", path, strerror(errno));
        return false;
    }
    um = umask(0);
    umask(um);
    fchmod(fd, 0666 & ~um);       /* права как у обычного файла, а не 0600 от mkstemp */

    sink.fd = fd;
    sink.err = 0;
    cs = cairo_surface_write_to_png_stream(surf, png_sink, &sink);
    if (cs != CAIRO_STATUS_SUCCESS || close(fd) != 0) {
        snprintf(err, errlen, "не удалось записать %.200s: %s", path,
                 sink.err ? strerror(sink.err) : cairo_status_to_string(cs));
        unlink(tmp);
        return false;
    }
    if (rename(tmp, path) != 0) {
        snprintf(err, errlen, "не удалось сохранить %.200s: %s", path, strerror(errno));
        unlink(tmp);
        return false;
    }
    return true;
}

/* ------------------------------------------------------------------------
 * Командная строка
 * ------------------------------------------------------------------------ */

typedef struct {
    const char *name;
    int64_t     seconds;
    bool        since_midnight;
} Preset;

static const Preset PRESETS[] = {
    {"1h",    3600,       false},
    {"24h",   86400,      false},
    {"7d",    7 * 86400,  false},
    {"31d",   31 * 86400, false},
    {"today", 0,          true},
};
#define NPRESETS (sizeof PRESETS / sizeof PRESETS[0])

static void usage(FILE *out, const char *prog)
{
    fprintf(out,
        "Использование: %s <датчик|all> <режим> [опции] [<путь_к_бд>]\n"
        "\n"
        "Датчики:\n"
        "  DS18B20_temp            температура на улице\n"
        "  BMP280_press            атмосферное давление\n"
        "  HTU21D_hum              влажность воздуха\n"
        "  BMP280_HTU21D_avg_temp  температура в помещении\n"
        "  all                     все четыре графика за один запуск (нужна опция -O)\n"
        "\n"
        "Режимы:\n"
        "  1h                      последний 1 час\n"
        "  24h                     последние сутки\n"
        "  today                   с начала текущих суток\n"
        "  workday                 с начала рабочего дня (workday_start из файла настроек, по умолчанию 06:00)\n"
        "  7d                      последние 7 дней\n"
        "  31d                     последний месяц (31 день)\n"
        "  day <дата>              указанные сутки целиком (ГГГГ-ММ-ДД или ДД.ММ.ГГГГ)\n"
        "  range <начало> <конец>  указанный диапазон (Epoch Time, секунды)\n"
        "  from <начало>           с указанного времени до настоящего момента (Epoch Time)\n"
        "\n"
        "Опции (можно указывать в любом месте):\n"
        "  -o, --output <файл>     файл PNG (для одного датчика)\n"
        "  -O, --outdir <каталог>  каталог для файлов с именами архива:\n"
        "                          temperature_ds18b20.png, pressure_bmp280.png,\n"
        "                          humidity_htu21d.png, temperature_bmp280_htu21d.png\n"
        "  -c, --config <файл>     файл настроек weather-mail (по умолчанию " DEFAULT_CONFIG ")\n"
        "  -v, --verbose           подробности (размеры и область графика)\n"
        "  -h, --help              эта справка\n"
        "      --version           версия программы\n"
        "  --                      дальше идут только пути (если путь начинается с '-')\n"
        "\n"
        "База по умолчанию: " DEFAULT_DB "\n"
        "Каталог для -o и -O должен существовать. Если за период нет данных, файл не создаётся.\n"
        "Коды возврата: 0 - успех, 1 - ошибка выполнения или нет данных, 2 - неверные аргументы.\n"
        "\n"
        "Примеры:\n"
        "  %s BMP280_press 24h -o /tmp/pressure.png\n"
        "  %s all day 2026-11-15 -O /weather_station_plot_archive/2026-11-15\n"
        "  %s DS18B20_temp range 1704067200 1704153600 /home/user/db.db -o t.png\n",
        prog, prog, prog, prog);
}

static int usage_error(const char *prog, const char *msg)
{
    fprintf(stderr, "Ошибка: %s\nСправка: %s --help\n", msg, prog);
    return RC_USAGE;
}

int main(int argc, char **argv)
{
    const char *prog = (argc > 0 && argv[0] != NULL) ? argv[0] : "weather-plot";
    const char *pos[MAX_POSITIONAL];
    const char *db_path = DEFAULT_DB, *out_file = NULL, *out_dir = NULL;
    const char *config_path = DEFAULT_CONFIG;
    bool config_given = false;
    bool opts_done = false, all = false;
    int npos = 0, idx = 2, sel = -1;
    char err[ERRLEN];
    Period period;
    Series series[NSENSORS];
    time_t now;
    int made = 0, nodata = 0, failed = 0;

    memset(series, 0, sizeof series);
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];

        if (!opts_done && strcmp(a, "--") == 0) {
            opts_done = true;
        } else if (!opts_done && a[0] == '-' && a[1] != '\0') {
            if (strcmp(a, "-v") == 0 || strcmp(a, "--verbose") == 0) {
                g_verbose = true;
            } else if (strcmp(a, "-c") == 0 || strcmp(a, "--config") == 0) {
                if (++i >= argc)
                    return usage_error(prog, "после -c/--config нужно указать файл настроек");
                config_path = argv[i];
                config_given = true;
            } else if (strcmp(a, "-h") == 0 || strcmp(a, "--help") == 0) {
                usage(stdout, prog);
                return RC_OK;
            } else if (strcmp(a, "--version") == 0) {
                printf("weather-plot %s\n", VERSION);
                return RC_OK;
            } else if (strcmp(a, "-o") == 0 || strcmp(a, "--output") == 0 ||
                       strcmp(a, "-O") == 0 || strcmp(a, "--outdir") == 0) {
                bool is_file = (a[1] == 'o' || strcmp(a, "--output") == 0);

                if (++i >= argc) {
                    snprintf(err, sizeof err, "после %s нужно указать %s", a, is_file ? "файл" : "каталог");
                    return usage_error(prog, err);
                }
                if (is_file) out_file = argv[i]; else out_dir = argv[i];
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
    if (npos < 2) {
        usage(stderr, prog);
        return RC_USAGE;
    }

    if (strcmp(pos[0], "all") == 0) {
        all = true;
    } else {
        for (size_t i = 0; i < NSENSORS; i++)
            if (strcmp(pos[0], SENSORS[i].column) == 0)
                sel = (int)i;
        if (sel < 0) {
            snprintf(err, sizeof err, "неизвестный датчик: %s", pos[0]);
            return usage_error(prog, err);
        }
    }
    if (out_file != NULL && out_dir != NULL)
        return usage_error(prog, "опции -o и -O нельзя использовать вместе");
    if (all && out_file != NULL)
        return usage_error(prog, "для режима all нужен каталог (-O), а не файл (-o)");
    if (out_file == NULL && out_dir == NULL)
        return usage_error(prog, all ? "не указан каталог для графиков (-O)" : "не указан файл (-o) или каталог (-O)");

    now = time(NULL);
    period.end = (int64_t)now;
    {
        const Preset *preset = NULL;

        for (size_t i = 0; i < NPRESETS; i++)
            if (strcmp(pos[1], PRESETS[i].name) == 0)
                preset = &PRESETS[i];
        if (preset != NULL) {
            if (preset->since_midnight) {
                if (!local_midnight(now, &period.start)) {
                    fprintf(stderr, "Ошибка: не удалось определить начало текущих суток\n");
                    return RC_RUNTIME;
                }
            } else {
                period.start = (int64_t)now - preset->seconds;
            }
        } else if (strcmp(pos[1], "workday") == 0) {
            int sec;

            if (!read_workday_start(config_path, config_given, &sec, err, sizeof err)) {
                fprintf(stderr, "Ошибка: %s\n", err);
                return RC_RUNTIME;
            }
            if (!workday_start(now, sec, &period.start)) {
                fprintf(stderr, "Ошибка: не удалось определить начало рабочего дня\n");
                return RC_RUNTIME;
            }
        } else if (strcmp(pos[1], "range") == 0) {
            if (npos < 4 || !parse_epoch(pos[2], &period.start) || !parse_epoch(pos[3], &period.end))
                return usage_error(prog, "режим range требует два числа (Epoch Time в секундах): range <начало> <конец>");
            if (period.start >= period.end)
                return usage_error(prog, "время начала должно быть меньше времени окончания");
            idx = 4;
        } else if (strcmp(pos[1], "from") == 0) {
            if (npos < 3 || !parse_epoch(pos[2], &period.start))
                return usage_error(prog, "режим from требует число (Epoch Time в секундах): from <начало>");
            if (period.start >= period.end)
                return usage_error(prog, "время начала должно быть меньше текущего времени");
            idx = 3;
        } else if (strcmp(pos[1], "day") == 0) {
            if (npos < 3 || !parse_day(pos[2], &period))
                return usage_error(prog, "режим day требует дату: day ГГГГ-ММ-ДД или day ДД.ММ.ГГГГ");
            idx = 3;
        } else {
            snprintf(err, sizeof err, "неизвестный режим: %s", pos[1]);
            return usage_error(prog, err);
        }
    }
    if (npos > idx)
        db_path = pos[idx];
    if (npos > idx + 1)
        return usage_error(prog, "лишние аргументы после пути к базе");

    if (!fetch_series(db_path, &period, series, err, sizeof err)) {
        fprintf(stderr, "Ошибка: %s\n", err);
        for (size_t i = 0; i < NSENSORS; i++) series_free(&series[i]);
        return RC_RUNTIME;
    }

    for (int i = 0; i < (int)NSENSORS; i++) {
        char path[PATH_MAX];

        if (!all && i != sel)
            continue;
        if (series[i].n == 0) {
            fprintf(stderr, "Предупреждение: нет данных для датчика %s в заданном диапазоне, график не создан\n",
                    SENSORS[i].column);
            nodata++;
            continue;
        }
        if (out_file != NULL)
            snprintf(path, sizeof path, "%s", out_file);
        else if (snprintf(path, sizeof path, "%s/%s", out_dir, SENSORS[i].file) >= (int)sizeof path) {
            fprintf(stderr, "Ошибка: слишком длинный путь: %s/%s\n", out_dir, SENSORS[i].file);
            failed++;
            continue;
        }
        if (!render(&SENSORS[i], &series[i], &period, (int64_t)now, path, err, sizeof err)) {
            fprintf(stderr, "Ошибка: %s\n", err);
            failed++;
            continue;
        }
        printf("График сохранён: %s (точек: %zu)\n", path, series[i].n);
        made++;
    }
    for (size_t i = 0; i < NSENSORS; i++) series_free(&series[i]);
    release_fonts();

    if (failed > 0 || made == 0)
        return RC_RUNTIME;
    return RC_OK;
}
