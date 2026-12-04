/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_net.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#include "ws_net.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
#include <time.h>

#include "driver/gpio.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_sntp.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "sdkconfig.h"
#include "ws_rlog.h"

static const char *TAG = "net";

#define BIT_IP        BIT0
#define SOCK_TIMEOUT_S 5

static EventGroupHandle_t s_ev;
static esp_timer_handle_t s_reconnect_timer;
static uint32_t s_attempt;
static volatile int64_t s_down_since_us;      /* с какого момента нет Wi-Fi; 0 - есть */
static volatile int64_t s_last_send_us;
static bool s_started;
static bool s_had_ip;                          /* подключение уже было с момента запуска */
static int s_last_reason;                      /* причина последнего отключения Wi-Fi */

/* ------------------------------------------------------------------ */
/* Wi-Fi                                                               */
/* ------------------------------------------------------------------ */

static void reconnect_cb(void *arg)
{
    esp_err_t err = esp_wifi_connect();
    if (err != ESP_OK && err != ESP_ERR_WIFI_CONN)
        ESP_LOGW(TAG, "esp_wifi_connect: %s", esp_err_to_name(err));
}

static void schedule_reconnect(void)
{
    uint32_t ms = ws_backoff_ms(s_attempt++, 1000, 30000);
    ESP_LOGI(TAG, "повторное подключение к Wi-Fi через %u мс (попытка %u)", (unsigned)ms, (unsigned)s_attempt);
    esp_timer_stop(s_reconnect_timer);
    esp_timer_start_once(s_reconnect_timer, (uint64_t)ms * 1000);
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *d = data;
        int reason = d ? d->reason : -1;
        bool was_up = (xEventGroupGetBits(s_ev) & BIT_IP) != 0;

        xEventGroupClearBits(s_ev, BIT_IP);       /* старая прошивка этот бит не сбрасывала никогда */
        if (s_down_since_us == 0)
            s_down_since_us = esp_timer_get_time();
        s_last_reason = reason;
        if (was_up)                                /* на сервер - только сам факт потери связи, а не каждую неудачную попытку */
            RLOGW("wifi", "Wi-Fi потерян (причина %d)", reason);
        else
            ESP_LOGW(TAG, "Wi-Fi: подключиться не удалось (причина %d)", reason);
        schedule_reconnect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *e = data;
        char ip[16];
        wifi_ap_record_t ap;
        int rssi = 0, ch = 0;
        uint32_t down_s = s_down_since_us ? (uint32_t)((esp_timer_get_time() - s_down_since_us) / 1000000) : 0;

        snprintf(ip, sizeof ip, IPSTR, IP2STR(&e->ip_info.ip));
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
            rssi = ap.rssi;
            ch = ap.primary;
        }
        if (s_had_ip)
            RLOGI("wifi", "Wi-Fi восстановлен: адрес %s, сигнал %d дБм, канал %d; связи не было %u с, попыток %u, причина потери %d",
                  ip, rssi, ch, (unsigned)down_s, (unsigned)s_attempt, s_last_reason);
        else
            RLOGI("wifi", "подключено к Wi-Fi: адрес %s, сигнал %d дБм, канал %d, попыток подключения %u",
                  ip, rssi, ch, (unsigned)s_attempt);
        s_had_ip = true;
        s_attempt = 0;
        s_down_since_us = 0;
        xEventGroupSetBits(s_ev, BIT_IP);
    }
}

static esp_err_t wifi_start(void)
{
    s_ev = xEventGroupCreate();
    if (!s_ev)
        return ESP_ERR_NO_MEM;

    const esp_timer_create_args_t targs = { .callback = reconnect_cb, .name = "wifi_reconnect" };
    esp_err_t err = esp_timer_create(&targs, &s_reconnect_timer);
    if (err != ESP_OK)
        return err;

    err = esp_netif_init();
    if (err != ESP_OK)
        return err;
    esp_netif_t *netif = esp_netif_create_default_wifi_sta();
    if (!netif)
        return ESP_FAIL;
    esp_netif_set_hostname(netif, CONFIG_WS_HOSTNAME);

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    err = esp_wifi_init(&cfg);
    if (err != ESP_OK)
        return err;
    esp_wifi_set_storage(WIFI_STORAGE_RAM);       /* не писать настройки Wi-Fi во флэш при каждом запуске */

    err = esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL);
    if (err != ESP_OK)
        return err;
    err = esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL);
    if (err != ESP_OK)
        return err;

    wifi_config_t wc = { 0 };
    strlcpy((char *)wc.sta.ssid, CONFIG_WS_WIFI_SSID, sizeof wc.sta.ssid);
    strlcpy((char *)wc.sta.password, CONFIG_WS_WIFI_PASSWORD, sizeof wc.sta.password);
    wc.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;   /* не ниже WPA2; WPA3 допустим */
    wc.sta.pmf_cfg.capable = true;
    wc.sta.pmf_cfg.required = false;

    s_down_since_us = esp_timer_get_time();
    err = esp_wifi_set_mode(WIFI_MODE_STA);
    if (err == ESP_OK) err = esp_wifi_set_config(WIFI_IF_STA, &wc);
    if (err == ESP_OK) err = esp_wifi_start();
    return err;
}

bool ws_net_wifi_connected(void)
{
    return s_ev && (xEventGroupGetBits(s_ev) & BIT_IP);
}

uint32_t ws_net_offline_s(void)
{
    int64_t since = s_down_since_us;
    if (!s_started || since == 0)
        return 0;
    return (uint32_t)((esp_timer_get_time() - since) / 1000000);
}

uint32_t ws_net_since_send_s(void)
{
    return (uint32_t)((esp_timer_get_time() - s_last_send_us) / 1000000);
}

/* ------------------------------------------------------------------ */
/* Время                                                               */
/* ------------------------------------------------------------------ */

bool ws_net_time_valid(void)
{
    return ws_time_valid((int64_t)time(NULL), CONFIG_WS_MIN_VALID_TIME);
}

/* Результат синхронизации. Обратный вызов SNTP работает в потоке lwIP, поэтому только запоминает данные,
 * а сообщение формирует ws_net_housekeeping(). */
static volatile bool s_sync_pending;
static volatile bool s_sync_first;
static volatile int64_t s_sync_offset_ms;      /* насколько изменились часы (не для первой синхронизации) */
static volatile int64_t s_sync_wall_s;
static int64_t s_prev_wall_us, s_prev_mono_us;

static void sntp_cb(struct timeval *tv)
{
    int64_t wall = (int64_t)tv->tv_sec * 1000000 + tv->tv_usec;
    int64_t mono = esp_timer_get_time();

    s_sync_first = (s_prev_mono_us == 0);
    s_sync_offset_ms = s_sync_first ? 0 : (wall - (s_prev_wall_us + (mono - s_prev_mono_us))) / 1000;
    s_sync_wall_s = tv->tv_sec;
    s_prev_wall_us = wall;
    s_prev_mono_us = mono;
    s_sync_pending = true;
}

static void sntp_begin(void)
{
    esp_sntp_stop();
    esp_sntp_set_time_sync_notification_cb(sntp_cb);
    esp_sntp_setoperatingmode(SNTP_OPMODE_POLL);
    int n = 0;
    if (CONFIG_WS_NTP_SERVER_1[0]) esp_sntp_setservername(n++, CONFIG_WS_NTP_SERVER_1);
    if (CONFIG_WS_NTP_SERVER_2[0]) esp_sntp_setservername(n++, CONFIG_WS_NTP_SERVER_2);
    if (CONFIG_WS_NTP_SERVER_3[0]) esp_sntp_setservername(n++, CONFIG_WS_NTP_SERVER_3);
    esp_sntp_init();
}

void ws_net_housekeeping(void)
{
    static int64_t last_restart_us;
    static bool begun;

    if (s_sync_pending) {
        s_sync_pending = false;
        char tb[24];
        time_t t = (time_t)s_sync_wall_s;
        struct tm tm;
        gmtime_r(&t, &tm);
        strftime(tb, sizeof tb, "%Y-%m-%d %H:%M:%S", &tm);
        long long off = s_sync_offset_ms;
        if (s_sync_first)
            RLOGI("ntp", "время получено по NTP: %s UTC", tb);
        else if (off > 1000 || off < -1000)       /* обычные уточнения (доли секунды) на сервер не отправляем */
            RLOGW("ntp", "NTP изменил часы на %+lld мс, сейчас %s UTC", off, tb);
        else
            ESP_LOGI(TAG, "NTP: синхронизация выполнена, поправка %+lld мс", off);
    }

    if (!ws_net_wifi_connected())
        return;
    int64_t now = esp_timer_get_time();
    if (!begun) {                                  /* первый запуск SNTP - когда появилась сеть */
        begun = true;
        last_restart_us = now;
        sntp_begin();
        return;
    }
    /* Время так и не стало правдоподобным: клиент SNTP мог «застрять» - перезапускаем раз в минуту */
    if (!ws_net_time_valid() && now - last_restart_us > 60LL * 1000000) {
        RLOGW_EVERY(600, "ntp", "время не получено по NTP, клиент перезапущен");
        last_restart_us = now;
        sntp_begin();
    }
}

/* ------------------------------------------------------------------ */
/* Отправка пакетов                                                    */
/* ------------------------------------------------------------------ */

typedef struct {
    ws_reading_t r;
    int64_t end_us;
} pending_t;

static QueueHandle_t s_q;
static int s_sock = -1;
static uint32_t s_sent, s_dropped, s_connects;

static void sock_close(void)
{
    if (s_sock >= 0) {
        close(s_sock);
        s_sock = -1;
    }
}

/* Соединение считается живым, если сервер его не закрыл. Так обнаруживается перезапуск сервера
 * ДО отправки (иначе первый пакет после перезапуска уходит в закрытый сокет и теряется). */
static bool sock_alive(void)
{
    if (s_sock < 0)
        return false;
    char buf[64];
    int n = recv(s_sock, buf, sizeof buf, MSG_PEEK | MSG_DONTWAIT);
    if (n == 0)
        return false;                              /* сервер закрыл соединение */
    if (n < 0)
        return errno == EWOULDBLOCK || errno == EAGAIN;
    recv(s_sock, buf, sizeof buf, MSG_DONTWAIT);   /* сервер ничего не должен присылать; лишнее выбрасываем */
    return true;
}

/* Подключение к серверу (IP из настроек) на указанный порт с таймаутом; -1 - не удалось.
 * report=true: ошибки подключения уходят и на weather-log (для канала данных; канал журнала сам себя не «рапортует») */
static int tcp_connect(int port, bool report)
{
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(port) };
    if (inet_pton(AF_INET, CONFIG_WS_SERVER_IP, &addr.sin_addr) != 1) {
        ESP_LOGE(TAG, "неверный IP сервера: %s", CONFIG_WS_SERVER_IP);
        return -1;
    }

    int s = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (s < 0)
        return -1;

    int flags = fcntl(s, F_GETFL, 0);
    fcntl(s, F_SETFL, flags | O_NONBLOCK);        /* connect с таймаутом: блокирующий мог бы висеть десятки секунд */
    int rc = connect(s, (struct sockaddr *)&addr, sizeof addr);
    int soerr = 0, sel = 1;
    if (rc < 0 && errno != EINPROGRESS) {
        soerr = errno;
    } else if (rc < 0) {
        fd_set wfds;
        FD_ZERO(&wfds);
        FD_SET(s, &wfds);
        struct timeval tv = { .tv_sec = SOCK_TIMEOUT_S };
        sel = select(s + 1, NULL, &wfds, NULL, &tv);
        socklen_t len = sizeof soerr;
        if (sel > 0 && getsockopt(s, SOL_SOCKET, SO_ERROR, &soerr, &len) < 0)
            soerr = errno;
    }
    if (sel <= 0 || soerr != 0) {
        if (report)
            RLOGW_EVERY(300, "tcp", "не удалось подключиться к серверу данных %s:%d (%s, errno %d)",
                        CONFIG_WS_SERVER_IP, port, sel <= 0 ? "таймаут" : "отказ", soerr);
        else
            ESP_LOGW(TAG, "не удалось подключиться к %s:%d (%s, errno %d)", CONFIG_WS_SERVER_IP, port,
                     sel <= 0 ? "таймаут" : "отказ", soerr);
        close(s);
        return -1;
    }
    fcntl(s, F_SETFL, flags);

    struct timeval snd = { .tv_sec = SOCK_TIMEOUT_S };
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &snd, sizeof snd);
    int one = 1;
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    return s;
}

static esp_err_t sock_connect(void)
{
    int s = tcp_connect(CONFIG_WS_SERVER_PORT, true);
    if (s < 0)
        return ESP_FAIL;

    int one = 1, idle = 30, intvl = 10, cnt = 3;
    setsockopt(s, SOL_SOCKET, SO_KEEPALIVE, &one, sizeof one);
    setsockopt(s, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof idle);
    setsockopt(s, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof intvl);
    setsockopt(s, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof cnt);

    s_sock = s;
    s_connects++;
    RLOGI("tcp", "соединение с сервером данных %s:%d установлено (№%u)", CONFIG_WS_SERVER_IP, CONFIG_WS_SERVER_PORT,
          (unsigned)s_connects);
    return ESP_OK;
}

static bool send_all_fd(int fd, const uint8_t *p, size_t len)
{
    while (len) {
        int n = send(fd, p, len, 0);
        if (n <= 0)
            return false;
        p += n;
        len -= (size_t)n;
    }
    return true;
}

static bool send_reading(const ws_reading_t *r)
{
    uint8_t pkt[WS_PACKET_SIZE];
    ws_packet_encode(r, pkt);

    for (int attempt = 0; attempt < 2; attempt++) {   /* вторая попытка - на свежем соединении */
        if (!sock_alive()) {
            sock_close();
            if (sock_connect() != ESP_OK)
                return false;
        }
        if (send_all_fd(s_sock, pkt, sizeof pkt))
            return true;
        RLOGW_EVERY(300, "tcp", "ошибка отправки данных (errno %d), соединение пересоздаётся", errno);
        sock_close();
    }
    return false;
}

static void sender_task(void *arg)
{
    esp_task_wdt_add(NULL);

    pending_t cur;
    bool have = false;
    uint32_t failures = 0;
    int64_t next_try_us = 0;

    for (;;) {
        esp_task_wdt_reset();

        if (!have) {
            if (xQueueReceive(s_q, &cur, pdMS_TO_TICKS(5000)) != pdTRUE)
                continue;
            have = true;
            failures = 0;
            next_try_us = 0;
        } else {
            pending_t newer;
            if (xQueueReceive(s_q, &newer, 0) == pdTRUE) {
                RLOGW("data", "предыдущий пакет не ушёл и заменён новым (потеряно всего %u)", (unsigned)s_dropped + 1);
                s_dropped++;
                cur = newer;
                failures = 0;
                next_try_us = 0;
            }
        }

        int64_t now = esp_timer_get_time();
        int64_t age_s = (now - cur.end_us) / 1000000;
        if (age_s > CONFIG_WS_MAX_PACKET_AGE_S) {
            RLOGW("data", "пакет устарел (%lld с) и не отправлен: сервер записал бы его с чужим временем (потеряно всего %u)", (long long)age_s, (unsigned)s_dropped + 1);
            s_dropped++;
            have = false;
            continue;
        }
        if (now < next_try_us || !ws_net_wifi_connected()) {
            vTaskDelay(pdMS_TO_TICKS(500));
            continue;
        }

        ws_reading_t r = cur.r;
        if (ws_net_time_valid()) {
            r.ts = (int64_t)time(NULL) - age_s;       /* момент окончания окна по настоящим часам */
        } else {
            /* Времени нет (NTP недоступен). Метка 0 - сигнал серверу: «время станции неверно». Сервер подставит
             * своё время или, если его часы тоже не заведены, отложит запись до их синхронизации. */
            r.ts = 0;
            RLOGW_EVERY(600, "data", "времени нет: пакеты уходят с нулевой меткой, время поставит сервер");
        }

        gpio_set_level(CONFIG_WS_GPIO_LED_TRX, 1);
        bool ok = send_reading(&r);
        gpio_set_level(CONFIG_WS_GPIO_LED_TRX, 0);

        if (ok) {
            s_sent++;
            s_last_send_us = esp_timer_get_time();
            ESP_LOGI(TAG, "отправлен пакет ts=%lld (возраст %lld с), всего %u, потеряно %u",
                     (long long)r.ts, (long long)age_s, (unsigned)s_sent, (unsigned)s_dropped);
            have = false;
        } else {
            failures++;
            next_try_us = esp_timer_get_time() + (int64_t)ws_backoff_ms(failures - 1, 2000, 15000) * 1000;
            ESP_LOGW(TAG, "отправить не удалось (подряд: %u)", (unsigned)failures);
        }
    }
}

#if CONFIG_WS_LOG_ENABLE
/* Отправка служебных сообщений на weather-log: только при подключённом Wi-Fi, соединение на каждую пачку,
 * доставка не проверяется. Если сервер недоступен, сообщения копятся в очереди (ws_rlog) и уходят позже. */
static void rlog_task(void *arg)
{
    esp_task_wdt_add(NULL);

    uint32_t fails = 0;
    int64_t next_try_us = 0;
    char line[WS_RLOG_TEXT + 64];

    for (;;) {
        esp_task_wdt_reset();
        vTaskDelay(pdMS_TO_TICKS(1000));

        ws_rlog_msg_t m;
        if (!ws_rlog_peek(&m) || !ws_net_wifi_connected() || esp_timer_get_time() < next_try_us)
            continue;

        int s = tcp_connect(CONFIG_WS_LOG_PORT, false);
        if (s < 0) {
            fails++;
            next_try_us = esp_timer_get_time() + (int64_t)ws_backoff_ms(fails - 1, 5000, 300000) * 1000;
            continue;
        }
        fails = 0;

        uint32_t lost = ws_rlog_take_dropped();
        if (lost)
            ws_rlog('W', "rlog", "потеряно служебных сообщений из-за переполнения очереди: %u", (unsigned)lost);

        for (int sent = 0; sent < 40 && ws_rlog_peek(&m); sent++) {
            size_t n = ws_rlog_format(&m, line, sizeof line);
            if (!send_all_fd(s, (const uint8_t *)line, n))
                break;                             /* не ушло: сообщение остаётся в очереди */
            ws_rlog_pop();
        }
        close(s);
    }
}
#endif

void ws_net_get_stats(ws_net_stats_t *st)
{
    st->sent = s_sent;
    st->dropped = s_dropped;
    st->connects = s_connects;
}

int ws_net_rssi(void)
{
    wifi_ap_record_t ap;
    return (ws_net_wifi_connected() && esp_wifi_sta_get_ap_info(&ap) == ESP_OK) ? ap.rssi : 0;
}

void ws_net_submit(const ws_reading_t *r, int64_t end_us)
{
    if (!s_q)
        return;
    pending_t p = { .r = *r, .end_us = end_us };
    xQueueOverwrite(s_q, &p);
}

esp_err_t ws_net_start(void)
{
    gpio_reset_pin(CONFIG_WS_GPIO_LED_TRX);
    gpio_set_direction(CONFIG_WS_GPIO_LED_TRX, GPIO_MODE_OUTPUT);
    gpio_set_level(CONFIG_WS_GPIO_LED_TRX, 0);

    if (CONFIG_WS_WIFI_SSID[0] == '\0') {
        ESP_LOGE(TAG, "SSID не задан (см. sdkconfig.secrets): станция только измеряет и пишет в лог");
        return ESP_ERR_INVALID_ARG;
    }

    s_last_send_us = esp_timer_get_time();
    s_q = xQueueCreate(1, sizeof(pending_t));
    if (!s_q)
        return ESP_ERR_NO_MEM;

    esp_err_t err = wifi_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Wi-Fi не запустился: %s", esp_err_to_name(err));
        return err;
    }
    s_started = true;

    if (xTaskCreate(sender_task, "sender", 4096, NULL, 4, NULL) != pdPASS)
        return ESP_ERR_NO_MEM;
#if CONFIG_WS_LOG_ENABLE
    if (xTaskCreate(rlog_task, "rlog", 4096, NULL, 3, NULL) != pdPASS)
        return ESP_ERR_NO_MEM;
#endif
    return ESP_OK;
}
