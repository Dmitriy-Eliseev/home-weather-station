/*
 * Program:   weather-log
 * File:      weather-log.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * weather-log - приёмник служебных сообщений погодной станции.
 *
 * Станция (esp32-s2_weather-station_v3) присылает по TCP на порт 8752 короткие текстовые
 * сообщения: подключение к Wi-Fi, результат синхронизации времени, неисправности датчиков,
 * некорректные данные, перезапуски. Измерения сюда не попадают - они идут в weather-server.
 * Подтверждений станция не ждёт, ответов программа не отправляет.
 *
 * Формат сообщения (одна строка в кодировке UTF-8, поля разделены символом табуляции, конец строки \n):
 *
 *     <unix_time>\t<uptime_сек>\t<уровень>\t<метка>\t<текст>\n
 *
 *   unix_time - время станции в момент события (0 - у станции ещё не было времени)
 *   uptime    - сколько секунд станция работает
 *   уровень   - E (ошибка), W (предупреждение), I (информация)
 *   метка     - короткое имя подсистемы (wifi, ntp, sensors...)
 *
 * Строка, не подходящая под формат, всё равно записывается (с уровнем «?»).
 *
 * Результат - обычный текстовый файл (по умолчанию /weather_fs/weather-station.log), по одной строке
 * на сообщение, время приёма - по часам сервера. Размер файла ограничен: при достижении max_size_kb
 * файл переименовывается в «<файл>.1» (прежний .1 удаляется), и запись продолжается в новый файл.
 * Итого на диске не больше удвоенного max_size_kb.
 *
 * Устройство: один поток и poll(); сторожевой таймер systemd (Type=notify); файл открывается на
 * каждую запись и сразу закрывается, поэтому программа не держит блокировок и сама восстанавливается
 * после сбоев файловой системы; каталог не создаётся (если /weather_fs не смонтирован, данные не
 * попадут на системный накопитель).
 */

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define VERSION "1.0"
#define DEFAULT_CONF_FILE "/etc/weather-log.conf"

#define MAX_CLIENTS   8
#define LINE_BUF      1024            /* максимальная длина одного сообщения */
#define MIN_VALID_TS  1704067200LL    /* 2024-01-01: раньше - часы станции не заведены */
#define RATE_PER_SEC  20              /* средний предел сообщений в секунду (защита диска от лавины) */
#define RATE_BURST    200

/* ------------------------------------------------------------------------ */
/* Настройки                                                                */
/* ------------------------------------------------------------------------ */

static struct {
    int  port;
    char station_ip[64];              /* "any" - принимать от любого */
    char log_file[512];
    long max_kb;
    int  idle_sec;
} cfg = { 8752, "192.168.3.200", "/weather_fs/weather-station.log", 1024, 30 };

static volatile sig_atomic_t g_stop;
static int g_journal;                 /* вывод идёт в журнал systemd: можно ставить приоритеты <N> */

/* ------------------------------------------------------------------------ */
/* Вспомогательное                                                          */
/* ------------------------------------------------------------------------ */

static int64_t mono_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* Собственные сообщения программы - в журнал systemd (journalctl -u weather-log) */
static void logmsg(int prio, const char *fmt, ...)
{
    char buf[512];
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (g_journal)
        fprintf(stderr, "<%d>%s\n", prio, buf);
    else
        fprintf(stderr, "%s\n", buf);
}

#define LOG_ERR_  3
#define LOG_WARN_ 4
#define LOG_INFO_ 6

/* Не чаще раза в sec секунд (для повторяющихся ошибок) */
static int rate_ok(int64_t *last, int sec)
{
    int64_t now = mono_ms();
    if (*last != 0 && now - *last < (int64_t)sec * 1000)
        return 0;
    *last = now ? now : 1;
    return 1;
}

static void fmt_time(time_t t, char *out, size_t n)
{
    struct tm tm;
    localtime_r(&t, &tm);
    strftime(out, n, "%Y-%m-%d %H:%M:%S", &tm);
}

static void fmt_uptime(unsigned long long s, char *out, size_t n)
{
    unsigned long long d = s / 86400;
    s %= 86400;
    if (d)
        snprintf(out, n, "%llu д %02llu:%02llu:%02llu", d, s / 3600, s / 60 % 60, s % 60);
    else
        snprintf(out, n, "%02llu:%02llu:%02llu", s / 3600, s / 60 % 60, s % 60);
}

/* ------------------------------------------------------------------------ */
/* systemd: уведомления и сторожевой таймер                                 */
/* ------------------------------------------------------------------------ */

static int notify_fd = -1;
static struct sockaddr_un notify_addr;
static socklen_t notify_len;
static int64_t wd_interval_ms;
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
                notify_addr.sun_path[0] = '\0';
            notify_len = (socklen_t)(offsetof(struct sockaddr_un, sun_path) + strlen(path));
        }
    }
    if (usec && notify_fd >= 0 && !(wpid && (pid_t)atol(wpid) != getpid())) {
        long long us = atoll(usec);
        if (us > 0) {
            wd_interval_ms = us / 1000 / 3;
            if (wd_interval_ms < 500)
                wd_interval_ms = 500;
        }
    }
}

static void sd_notify_str(const char *msg)
{
    if (notify_fd >= 0)
        (void)sendto(notify_fd, msg, strlen(msg), MSG_NOSIGNAL, (struct sockaddr *)&notify_addr, notify_len);
}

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
/* Запись в файл                                                            */
/* ------------------------------------------------------------------------ */

static unsigned long long lost_records;

/* Дописать строку в файл журнала; при необходимости выполнить ротацию. 0 - успех */
static int append_line(const char *line, size_t len)
{
    static int64_t last_err;
    struct stat st;
    int fd, err = 0;

    fd = open(cfg.log_file, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0) {
        err = errno;
        goto fail;
    }
    if (fstat(fd, &st) == 0 && st.st_size > 0 && (long long)st.st_size + (long long)len > (long long)cfg.max_kb * 1024) {
        char old[sizeof cfg.log_file + 4];
        close(fd);
        snprintf(old, sizeof old, "%s.1", cfg.log_file);
        if (rename(cfg.log_file, old) != 0)
            logmsg(LOG_ERR_, "не удалось переименовать %s в %s: %s", cfg.log_file, old, strerror(errno));
        fd = open(cfg.log_file, O_WRONLY | O_APPEND | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
        if (fd < 0) {
            err = errno;
            goto fail;
        }
    }
    {
        ssize_t n = write(fd, line, len);
        if (n < 0 || (size_t)n != len) {
            err = n < 0 ? errno : EIO;
            close(fd);
            goto fail;
        }
    }
    close(fd);
    return 0;

fail:
    lost_records++;
    if (rate_ok(&last_err, 60))
        logmsg(LOG_ERR_, "запись в %s не удалась: %s (потеряно сообщений: %llu)", cfg.log_file, strerror(err), lost_records);
    return -1;
}

static void write_record(char level, const char *tag, const char *text, long long st_ts, long long up)
{
    char now_s[32], st_s[48], up_s[48], rec[LINE_BUF + 256];
    int n;

    fmt_time(time(NULL), now_s, sizeof now_s);
    if (st_ts >= MIN_VALID_TS)
        fmt_time((time_t)st_ts, st_s, sizeof st_s);
    else
        snprintf(st_s, sizeof st_s, "времени нет");
    if (up >= 0)
        fmt_uptime((unsigned long long)up, up_s, sizeof up_s);
    else
        snprintf(up_s, sizeof up_s, "-");

    n = snprintf(rec, sizeof rec, "%s %c %-8s %s  [станция: %s, работает %s]\n", now_s, level, tag, text, st_s, up_s);
    if (n < 0)
        return;
    if ((size_t)n >= sizeof rec)
        n = (int)sizeof rec - 1, rec[n - 1] = '\n';
    append_line(rec, (size_t)n);
}

/* ------------------------------------------------------------------------ */
/* Разбор сообщения                                                         */
/* ------------------------------------------------------------------------ */

/* Заменяет управляющие символы (в том числе ESC) на «?», чтобы нельзя было испортить файл. Табуляция остаётся. */
static void sanitize(char *s)
{
    for (unsigned char *p = (unsigned char *)s; *p; p++)
        if (*p < 0x20 && *p != '\t')
            *p = '?';
        else if (*p == 0x7F)
            *p = '?';
}

static unsigned long long dropped_rate;

static int rate_allow(void)
{
    static double tokens = RATE_BURST;
    static int64_t last;
    int64_t now = mono_ms();

    if (last)
        tokens += (double)(now - last) * RATE_PER_SEC / 1000.0;
    last = now;
    if (tokens > RATE_BURST)
        tokens = RATE_BURST;
    if (tokens < 1.0)
        return 0;
    tokens -= 1.0;
    return 1;
}

static void handle_line(char *line)
{
    char *f[5];
    char level = '?';
    char tag[24];
    int nf = 0;

    if (!rate_allow()) {
        dropped_rate++;
        return;
    }
    if (dropped_rate) {
        char m[128];
        snprintf(m, sizeof m, "пропущено сообщений из-за лимита частоты: %llu", dropped_rate);
        dropped_rate = 0;
        write_record('W', "server", m, 0, -1);
    }

    sanitize(line);

    /* поля: время, uptime, уровень, метка, текст (текст может содержать табуляции - их оставляем в нём) */
    f[nf++] = line;
    for (char *p = line; *p && nf < 5; p++) {
        if (*p == '\t') {
            *p = '\0';
            f[nf++] = p + 1;
        }
    }

    if (nf < 5) {                          /* не наш формат: записываем как есть */
        /* табуляции внутри уже превращены в \0 при разборе: склеиваем поля обратно пробелами */
        char raw[LINE_BUF];
        size_t pos = 0;
        for (int i = 0; i < nf && pos < sizeof raw - 1; i++) {
            size_t l = strlen(f[i]);
            if (i > 0 && pos < sizeof raw - 1)
                raw[pos++] = ' ';
            if (l > sizeof raw - 1 - pos)
                l = sizeof raw - 1 - pos;
            memcpy(raw + pos, f[i], l);
            pos += l;
        }
        raw[pos] = '\0';
        write_record('?', "-", raw, 0, -1);
        return;
    }

    {
        char *end;
        long long ts = strtoll(f[0], &end, 10);
        if (*end || end == f[0])
            ts = 0;
        long long up = strtoll(f[1], &end, 10);
        if (*end || end == f[1] || up < 0)
            up = -1;
        if (f[2][0] == 'E' || f[2][0] == 'W' || f[2][0] == 'I')
            level = f[2][0];

        size_t k = 0;
        for (const char *p = f[3]; *p && k < sizeof tag - 1; p++)
            tag[k++] = (isalnum((unsigned char)*p) || *p == '_' || *p == '-') ? *p : '_';
        tag[k] = '\0';
        if (k == 0)
            strcpy(tag, "-");

        write_record(level, tag, f[4], ts, up);
    }
}

/* ------------------------------------------------------------------------ */
/* Соединения                                                               */
/* ------------------------------------------------------------------------ */

struct conn {
    int fd;
    char ip[INET_ADDRSTRLEN];
    char buf[LINE_BUF];
    size_t len;
    int skip;                              /* слишком длинная строка: отбрасываем остаток до \n */
    int64_t last_ms;
};

static struct conn clients[MAX_CLIENTS];

static void close_client(struct conn *c)
{
    if (c->fd >= 0)
        close(c->fd);
    c->fd = -1;
    c->len = 0;
    c->skip = 0;
}

/* Обрабатывает накопленные в буфере полные строки */
static void drain_lines(struct conn *c)
{
    size_t start = 0;

    for (size_t i = 0; i < c->len; i++) {
        if (c->buf[i] != '\n')
            continue;
        if (c->skip) {
            c->skip = 0;                   /* конец слишком длинной строки */
        } else {
            size_t l = i - start;
            if (l > 0 && c->buf[start + l - 1] == '\r')
                l--;
            c->buf[start + l] = '\0';
            if (l > 0)
                handle_line(c->buf + start);
        }
        start = i + 1;
    }
    if (start > 0) {
        memmove(c->buf, c->buf + start, c->len - start);
        c->len -= start;
    }
    if (c->len >= sizeof c->buf - 1) {      /* буфер полон, а конца строки нет: записываем начало и пропускаем остаток */
        c->buf[sizeof c->buf - 1] = '\0';
        handle_line(c->buf);
        c->len = 0;
        c->skip = 1;
    }
}

static void client_read(struct conn *c)
{
    for (;;) {
        ssize_t n;
        size_t room = sizeof c->buf - 1 - c->len;

        if (room == 0) {
            drain_lines(c);
            continue;
        }
        n = recv(c->fd, c->buf + c->len, room, MSG_DONTWAIT);
        if (n > 0) {
            c->len += (size_t)n;
            c->last_ms = mono_ms();
            if (c->skip) {                  /* пока пропускаем остаток длинной строки, ищем её конец */
                char *nl = memchr(c->buf, '\n', c->len);
                if (!nl) {
                    c->len = 0;
                    continue;
                }
                c->skip = 0;
                c->len -= (size_t)(nl + 1 - c->buf);
                memmove(c->buf, nl + 1, c->len);
            }
            drain_lines(c);
            continue;
        }
        if (n == 0) {                       /* станция закрыла соединение: хвост без \n тоже сообщение */
            if (c->len > 0 && !c->skip) {
                c->buf[c->len] = '\0';
                handle_line(c->buf);
            }
            close_client(c);
            return;
        }
        if (errno == EAGAIN || errno == EWOULDBLOCK)
            return;
        if (errno == EINTR)
            continue;
        close_client(c);
        return;
    }
}

static void accept_clients(int lfd)
{
    static int64_t last_warn;

    for (;;) {
        struct sockaddr_in a;
        socklen_t al = sizeof a;
        int fd = accept4(lfd, (struct sockaddr *)&a, &al, SOCK_NONBLOCK | SOCK_CLOEXEC);
        char ip[INET_ADDRSTRLEN];
        struct conn *slot = NULL;

        if (fd < 0)
            return;
        inet_ntop(AF_INET, &a.sin_addr, ip, sizeof ip);
        if (strcmp(cfg.station_ip, "any") != 0 && strcmp(cfg.station_ip, ip) != 0) {
            if (rate_ok(&last_warn, 60))
                logmsg(LOG_WARN_, "соединение с чужого адреса %s отклонено (ожидается %s)", ip, cfg.station_ip);
            close(fd);
            continue;
        }
        for (int i = 0; i < MAX_CLIENTS; i++)
            if (clients[i].fd < 0) {
                slot = &clients[i];
                break;
            }
        if (!slot) {                        /* все слоты заняты: самое давнее соединение заменяем новым */
            slot = &clients[0];
            for (int i = 1; i < MAX_CLIENTS; i++)
                if (clients[i].last_ms < slot->last_ms)
                    slot = &clients[i];
            close_client(slot);
        }
        slot->fd = fd;
        snprintf(slot->ip, sizeof slot->ip, "%s", ip);
        slot->len = 0;
        slot->skip = 0;
        slot->last_ms = mono_ms();
    }
}

static int listen_socket(void)
{
    int on = 1, fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    struct sockaddr_in a;

    if (fd < 0)
        return -1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_ANY);
    a.sin_port = htons((uint16_t)cfg.port);
    if (bind(fd, (struct sockaddr *)&a, sizeof a) < 0 || listen(fd, 8) < 0) {
        int e = errno;
        close(fd);
        errno = e;
        return -1;
    }
    return fd;
}

/* ------------------------------------------------------------------------ */
/* Файл настроек                                                            */
/* ------------------------------------------------------------------------ */

static char *trim(char *s)
{
    char *e;
    while (isspace((unsigned char)*s))
        s++;
    e = s + strlen(s);
    while (e > s && isspace((unsigned char)e[-1]))
        *--e = '\0';
    return s;
}

static int to_int(const char *v, long lo, long hi, long *out)
{
    char *end;
    long x = strtol(v, &end, 10);
    if (*v == '\0' || *end != '\0' || x < lo || x > hi)
        return -1;
    *out = x;
    return 0;
}

static void load_conf(const char *path, int required)
{
    FILE *f = fopen(path, "r");
    char line[1024];
    int ln = 0;

    if (!f) {
        if (required || errno != ENOENT)
            logmsg(LOG_WARN_, "файл настроек %s не прочитан: %s, используются значения по умолчанию", path, strerror(errno));
        return;
    }
    while (fgets(line, sizeof line, f)) {
        char *p, *k, *v, *eq;
        long x;

        ln++;
        for (p = line; *p; p++)               /* комментарий: # в начале строки или после пробела */
            if (*p == '#' && (p == line || isspace((unsigned char)p[-1]))) {
                *p = '\0';
                break;
            }
        p = trim(line);
        if (*p == '\0')
            continue;
        eq = strchr(p, '=');
        if (!eq) {
            logmsg(LOG_WARN_, "%s:%d: ожидалось «параметр = значение», строка пропущена", path, ln);
            continue;
        }
        *eq = '\0';
        k = trim(p);
        v = trim(eq + 1);

        if (!strcmp(k, "port")) {
            if (to_int(v, 1, 65535, &x)) goto bad;
            cfg.port = (int)x;
        } else if (!strcmp(k, "station_ip")) {
            struct in_addr ia;
            if (strcmp(v, "any") != 0 && inet_pton(AF_INET, v, &ia) != 1) goto bad;
            snprintf(cfg.station_ip, sizeof cfg.station_ip, "%s", v);
        } else if (!strcmp(k, "log_file")) {
            if (v[0] != '/' || strlen(v) >= sizeof cfg.log_file - 4) goto bad;
            snprintf(cfg.log_file, sizeof cfg.log_file, "%s", v);
        } else if (!strcmp(k, "max_size_kb")) {
            if (to_int(v, 16, 1048576, &x)) goto bad;
            cfg.max_kb = x;
        } else if (!strcmp(k, "idle_timeout")) {
            if (to_int(v, 1, 86400, &x)) goto bad;
            cfg.idle_sec = (int)x;
        } else {
            logmsg(LOG_WARN_, "%s:%d: неизвестный параметр «%s», строка пропущена", path, ln, k);
        }
        continue;
bad:
        logmsg(LOG_WARN_, "%s:%d: неверное значение «%s» для параметра «%s», оставлено прежнее", path, ln, v, k);
    }
    fclose(f);
}

/* ------------------------------------------------------------------------ */

static void on_signal(int s)
{
    (void)s;
    g_stop = 1;
}

static void usage(const char *prog)
{
    printf("weather-log %s - приёмник служебных сообщений погодной станции\n\n"
           "Использование: %s [-c файл_настроек] [-T]\n"
           "  -c файл   файл настроек (по умолчанию %s)\n"
           "  -T        показать действующие настройки и выйти\n"
           "  -h        эта справка\n", VERSION, prog, DEFAULT_CONF_FILE);
}

int main(int argc, char **argv)
{
    const char *conf = DEFAULT_CONF_FILE;
    int conf_explicit = 0, test_only = 0, opt, lfd;
    struct sigaction sa;

    g_journal = getenv("JOURNAL_STREAM") != NULL;
    while ((opt = getopt(argc, argv, "c:Th")) != -1) {
        switch (opt) {
        case 'c': conf = optarg; conf_explicit = 1; break;
        case 'T': test_only = 1; break;
        default:  usage(argv[0]); return opt == 'h' ? 0 : 2;
        }
    }
    load_conf(conf, conf_explicit);

    if (test_only) {
        printf("port = %d\nstation_ip = %s\nlog_file = %s\nmax_size_kb = %ld\nidle_timeout = %d\n",
               cfg.port, cfg.station_ip, cfg.log_file, cfg.max_kb, cfg.idle_sec);
        return 0;
    }

    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
    signal(SIGHUP, SIG_IGN);

    sd_notify_init();
    for (int i = 0; i < MAX_CLIENTS; i++)
        clients[i].fd = -1;

    lfd = listen_socket();
    if (lfd < 0) {
        logmsg(LOG_ERR_, "не удалось открыть порт %d: %s", cfg.port, strerror(errno));
        return 1;
    }
    logmsg(LOG_INFO_, "weather-log %s: порт %d, станция %s, файл %s (до %ld КБ + копия .1)",
           VERSION, cfg.port, cfg.station_ip, cfg.log_file, cfg.max_kb);
    write_record('I', "server", "weather-log запущен", 0, -1);
    sd_notify_str("READY=1\nSTATUS=ожидание сообщений от станции");

    while (!g_stop) {
        struct pollfd fds[MAX_CLIENTS + 1];
        int idx[MAX_CLIENTS], n = 1;
        int64_t now;

        fds[0].fd = lfd;
        fds[0].events = POLLIN;
        for (int i = 0; i < MAX_CLIENTS; i++)
            if (clients[i].fd >= 0) {
                fds[n].fd = clients[i].fd;
                fds[n].events = POLLIN;
                idx[n] = i;
                n++;
            }
        if (poll(fds, (nfds_t)n, 1000) > 0) {
            for (int j = 1; j < n; j++)
                if (fds[j].revents & (POLLIN | POLLHUP | POLLERR))
                    client_read(&clients[idx[j]]);
            if (fds[0].revents & POLLIN)
                accept_clients(lfd);
        }
        now = mono_ms();
        for (int i = 0; i < MAX_CLIENTS; i++)
            if (clients[i].fd >= 0 && now - clients[i].last_ms > (int64_t)cfg.idle_sec * 1000)
                close_client(&clients[i]);
        watchdog_pet();
    }

    sd_notify_str("STOPPING=1");
    write_record('I', "server", "weather-log остановлен", 0, -1);
    for (int i = 0; i < MAX_CLIENTS; i++)
        close_client(&clients[i]);
    close(lfd);
    return 0;
}
