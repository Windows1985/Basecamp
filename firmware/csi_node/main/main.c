/*
 * Basecamp CSI node for the ESP32-S3.
 *
 * Joins the Pi's access point, pings the Pi 100 times a second and measures the radio channel
 * (CSI) on everything the Pi sends back. Each measurement goes to the Pi as one UDP datagram.
 * A sleeper between the two antennas changes the channel with every breath.
 *
 * Settings come from the NVS namespace "csi_cfg", written by firmware/flash.py. The same
 * binary runs on every node.
 */
#include <inttypes.h>
#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "nvs_flash.h"
#include "ping/ping_sock.h"

#include "packet.h"

#define PING_INTERVAL_MS 10
#define PING_TIMEOUT_MS 50       /* a lost reply must not hold up the next ping for long */
#define REPORT_SECONDS 10
#define SILENT_RESTART_SECONDS 120
#define QUEUE_LENGTH 32

static const char *TAG = "csi_node";

static struct {
    char ssid[33];
    char password[65];
    char target_ip[16];
    uint16_t target_port;
    uint8_t node_id;
} settings;

static QueueHandle_t packets;
static uint8_t ap_bssid[6];
static volatile uint32_t frames_sent;
static volatile int8_t last_rssi;

/*
 * The receiver gain is not in the public rx_ctrl structure. It sits in two reserved bytes;
 * this layout is from Espressif's esp-csi examples for the ESP32-S3 (csi_recv/app_main.c).
 */
typedef struct {
    unsigned : 32;
    unsigned : 32;
    unsigned : 32;
    unsigned : 32;
    unsigned : 32;
    unsigned : 16;
    unsigned fft_gain : 8;
    unsigned agc_gain : 8;
} rx_ctrl_gain_t;

/* ── Settings ─────────────────────────────────────────────────────────────── */

static bool load_settings(void)
{
    nvs_handle_t nvs;
    if (nvs_open("csi_cfg", NVS_READONLY, &nvs) != ESP_OK) {
        return false;
    }
    size_t ssid = sizeof(settings.ssid), password = sizeof(settings.password),
           ip = sizeof(settings.target_ip);
    bool ok = nvs_get_str(nvs, "wifi_ssid", settings.ssid, &ssid) == ESP_OK
        && nvs_get_str(nvs, "wifi_pass", settings.password, &password) == ESP_OK
        && nvs_get_str(nvs, "udp_ip", settings.target_ip, &ip) == ESP_OK
        && nvs_get_u16(nvs, "udp_port", &settings.target_port) == ESP_OK
        && nvs_get_u8(nvs, "node_id", &settings.node_id) == ESP_OK
        && inet_addr(settings.target_ip) != INADDR_NONE;
    nvs_close(nvs);
    return ok;
}

/* ── CSI ──────────────────────────────────────────────────────────────────── */

/* Runs in the WiFi task: copy, queue, return. */
static void on_csi(void *context, wifi_csi_info_t *info)
{
    static uint32_t sequence;
    if (!info || !info->buf || info->len < 2 * CSI_SUBCARRIERS
        || memcmp(info->mac, ap_bssid, sizeof(ap_bssid)) != 0) {
        return;
    }
    const rx_ctrl_gain_t *gain = (const rx_ctrl_gain_t *)&info->rx_ctrl;
    csi_packet_t packet;
    csi_packet_fill(&packet, settings.node_id, sequence++, info->rx_ctrl.rssi,
                    gain->agc_gain, (int8_t)gain->fft_gain, info->buf);
    last_rssi = info->rx_ctrl.rssi;
    xQueueSend(packets, &packet, 0);
}

static void send_packets(void *unused)
{
    struct sockaddr_in target = {
        .sin_family = AF_INET,
        .sin_port = htons(settings.target_port),
        .sin_addr.s_addr = inet_addr(settings.target_ip),
    };
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        ESP_LOGE(TAG, "no socket: errno %d", errno);
        esp_restart();
    }
    csi_packet_t packet;
    for (;;) {
        xQueueReceive(packets, &packet, portMAX_DELAY);
        if (sendto(sock, &packet, sizeof(packet), 0, (struct sockaddr *)&target,
                   sizeof(target)) == sizeof(packet)) {
            frames_sent++;
        }
    }
}

static void start_csi(void)
{
    /* The legacy training field is in every frame, whatever rate the Pi picks */
    const wifi_csi_config_t config = {
        .lltf_en = true,
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = true,
        .channel_filter_en = true,
        .manu_scale = true,
        .shift = 1,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&config));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(on_csi, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

static void start_ping(void)
{
    esp_ping_config_t config = ESP_PING_DEFAULT_CONFIG();
    config.count = ESP_PING_COUNT_INFINITE;
    config.interval_ms = PING_INTERVAL_MS;
    config.timeout_ms = PING_TIMEOUT_MS;
    config.data_size = 1;
    config.task_stack_size = 3072;
    config.target_addr.type = ESP_IPADDR_TYPE_V4;
    config.target_addr.u_addr.ip4.addr = inet_addr(settings.target_ip);
    const esp_ping_callbacks_t callbacks = {0};
    esp_ping_handle_t ping;
    ESP_ERROR_CHECK(esp_ping_new_session(&config, &callbacks, &ping));
    ESP_ERROR_CHECK(esp_ping_start(ping));
    esp_log_level_set("ping_sock", ESP_LOG_NONE);   /* else 20 errors a second when offline */
}

/* ── WiFi ─────────────────────────────────────────────────────────────────── */

static void on_network(void *unused, esp_event_base_t base, int32_t id, void *data)
{
    static bool started;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED) {
        memcpy(ap_bssid, ((wifi_event_sta_connected_t *)data)->bssid, sizeof(ap_bssid));
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        ESP_LOGW(TAG, "not connected (reason %d), trying again",
                 ((wifi_event_sta_disconnected_t *)data)->reason);
        vTaskDelay(pdMS_TO_TICKS(1000));
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ESP_LOGI(TAG, "connected as " IPSTR,
                 IP2STR(&((ip_event_got_ip_t *)data)->ip_info.ip));
        if (!started) {
            started = true;
            start_csi();
            start_ping();
        }
    }
}

static void start_wifi(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    const wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_network, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_network, NULL));

    wifi_config_t config = {.sta = {.threshold.authmode = WIFI_AUTH_WPA2_PSK}};
    memcpy(config.sta.ssid, settings.ssid, strnlen(settings.ssid, sizeof(config.sta.ssid)));
    memcpy(config.sta.password, settings.password,
           strnlen(settings.password, sizeof(config.sta.password)));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &config));
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));
    ESP_ERROR_CHECK(esp_wifi_start());
    /* Power saving parks the radio between beacons, which would leave 10 frames a second */
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
}

/* ── Start ────────────────────────────────────────────────────────────────── */

void app_main(void)
{
    /* Never erase here: that would delete the settings flash.py wrote */
    if (nvs_flash_init() != ESP_OK || !load_settings()) {
        for (;;) {
            ESP_LOGE(TAG, "no settings yet. Run on your computer: "
                     "python firmware/flash.py --port PORT --node-id 1");
            vTaskDelay(pdMS_TO_TICKS(5000));
        }
    }
    ESP_LOGI(TAG, "Basecamp CSI node %u: network %s, sending to %s:%u", settings.node_id,
             settings.ssid, settings.target_ip, settings.target_port);

    packets = xQueueCreate(QUEUE_LENGTH, sizeof(csi_packet_t));
    ESP_ERROR_CHECK(packets ? ESP_OK : ESP_ERR_NO_MEM);
    start_wifi();   /* also starts the network stack, which send_packets needs */
    xTaskCreate(send_packets, "send", 4096, NULL, 5, NULL);

    int silent = 0;
    for (uint32_t before = 0;;) {
        vTaskDelay(pdMS_TO_TICKS(REPORT_SECONDS * 1000));
        uint32_t now = frames_sent;
        ESP_LOGI(TAG, "%" PRIu32 " frames/s, signal %d dBm", (now - before) / REPORT_SECONDS,
                 last_rssi);
        silent = now == before ? silent + REPORT_SECONDS : 0;
        before = now;
        if (silent >= SILENT_RESTART_SECONDS) {
            ESP_LOGE(TAG, "nothing sent for %d s, restarting", silent);
            esp_restart();
        }
    }
}
