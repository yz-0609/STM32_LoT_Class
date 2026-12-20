/* MQTT 3.1.1 over the ESP8266 transparent TCP connection.
 * Only QoS 0 is used for property posts and requested for the set subscription. */
#include "onenet.h"
#include "onenet_config.h"
#include "ESP8266/bsp_esp8266.h"
#include "DHT11/bsp_dht11.h"
#include "beep/bsp_beep.h"
#include "led/bsp_led.h"
#include "dwt_delay/core_delay.h"
#include <string.h>
#include <stdio.h>
#define JSMN_STATIC
#define JSMN_STRICT
#include "jsmn.h"

#define PROPERTY_ROOT "$sys/" ONENET_PRODUCT_ID "/" ONENET_DEVICE_NAME "/thing/property/"
#define SET_TOPIC PROPERTY_ROOT "set"
#define REPLY_TOPIC PROPERTY_ROOT "set_reply"
#define POST_TOPIC PROPERTY_ROOT "post"
#define FRAME_CAP 768

static uint8_t tx[FRAME_CAP], rx[FRAME_CAP];
static size_t used, received;
static uint16_t last_temp, last_humidity;
static bool have_sample, settings_due, buzzer_active, ping_pending;
static unsigned long post_id;
static char json[512];
extern volatile uint8_t esp_rx_overflow;

enum setting { LED_1, LED_2, LED_3, BUZZER_MODE, TEMP_MIN, TEMP_MAX, HUMIDITY_MIN,
               HUMIDITY_MAX, SETTING_COUNT };
enum value_type { BOOLEAN, INTEGER, TENTHS };
enum buzzer_mode { BUZZER_OFF, BUZZER_ON, BUZZER_AUTO };

static const struct {
    const char *name;
    enum value_type type;
    uint16_t max;
} properties[SETTING_COUNT] = {
    [LED_1] = {"led_1", BOOLEAN, 1},
    [LED_2] = {"led_2", BOOLEAN, 1},
    [LED_3] = {"led_3", BOOLEAN, 1},
    [BUZZER_MODE] = {"buzzer_mode", INTEGER, BUZZER_AUTO},
    [TEMP_MIN] = {"temp_min", TENTHS, 500},
    [TEMP_MAX] = {"temp_threshold", TENTHS, 500},
    [HUMIDITY_MIN] = {"humidity_min", TENTHS, 1000},
    [HUMIDITY_MAX] = {"humidity_max", TENTHS, 1000},
};

/* Temperature and humidity limits are stored in tenths. */
static uint16_t settings[SETTING_COUNT] = {
    [BUZZER_MODE] = BUZZER_AUTO,
    [TEMP_MAX] = 300,
    [HUMIDITY_MAX] = 1000,
};

enum session_state { WAIT_CONNECT, WAIT_SUBSCRIBE, ONLINE };
static enum session_state state;

static bool elapsed(uint32_t start, unsigned seconds)
{
    return (uint32_t)(CPU_TS_TmrRd() - start) >= SystemCoreClock * seconds;
}

static bool append(const void *data, size_t count)
{
    if (count > sizeof(tx) - used) return false;
    memcpy(tx + used, data, count);
    used += count;
    return true;
}

static bool mqtt_string(const char *s)
{
    size_t n = strlen(s);
    uint8_t length[2];
    length[0] = (uint8_t)(n >> 8);
    length[1] = (uint8_t)n;
    return append(length, 2) && append(s, n);
}

/* Reserve three bytes at the front: type plus up to two Remaining Length bytes. */
static void send_frame(uint8_t type)
{
    size_t remaining = used - 3;
    size_t start = remaining < 128 ? 1 : 0;
    size_t i = start;
    tx[i++] = type;
    tx[i++] = (uint8_t)((remaining & 127) | (remaining >= 128 ? 128 : 0));
    if (remaining >= 128) tx[i] = (uint8_t)(remaining / 128);
    for (i = start; i < used; ++i) {
        while (!USART_GetFlagStatus(macESP8266_USARTx, USART_FLAG_TXE)) {}
        USART_SendData(macESP8266_USARTx, tx[i]);
    }
}

static bool send_connect(void)
{
    static const uint8_t header[] = {0,4,'M','Q','T','T',4,0xc2,0,60};
    used = 3;
    if (!append(header,sizeof(header)) || !mqtt_string(ONENET_DEVICE_NAME)
        || !mqtt_string(ONENET_PRODUCT_ID) || !mqtt_string(ONENET_TOKEN)) return false;
    send_frame(0x10);
    return true;
}

static bool subscribe(void)
{
    static const uint8_t packet_id[] = {0,1}, qos = 0;
    used = 3;
    if (!append(packet_id,2) || !mqtt_string(SET_TOPIC) || !append(&qos,1)) return false;
    send_frame(0x82);
    return true;
}

static bool publish(const char *topic, const char *payload)
{
    used = 3;
    if (!mqtt_string(topic) || !append(payload,strlen(payload))) return false;
    send_frame(0x30);
    return true;
}

static void update_alarm(void)
{
    bool outside = have_sample && (last_temp < settings[TEMP_MIN] ||
        last_temp > settings[TEMP_MAX] || last_humidity < settings[HUMIDITY_MIN] ||
        last_humidity > settings[HUMIDITY_MAX]);
    bool active = settings[BUZZER_MODE] == BUZZER_ON ||
        (settings[BUZZER_MODE] == BUZZER_AUTO && outside);

    if (active) { BEEP_ON; }
    else { BEEP_OFF; }
    if (buzzer_active != active) settings_due = true;
    buzzer_active = active;
}

static bool report_settings(void)
{
    char value[12];
    size_t length;
    int i, written;

    written = snprintf(json, sizeof(json), "{\"id\":\"%lu\",\"params\":{", ++post_id);
    if (written < 0 || (size_t)written >= sizeof(json)) return false;
    length = (size_t)written;
    for (i = 0; i < SETTING_COUNT; ++i) {
        unsigned number = settings[i];
        switch (properties[i].type) {
        case BOOLEAN:
            strcpy(value, number ? "true" : "false");
            break;
        case INTEGER:
            snprintf(value, sizeof(value), "%u", number);
            break;
        case TENTHS:
            snprintf(value, sizeof(value), "%u.%u", number / 10u, number % 10u);
            break;
        }
        written = snprintf(json + length, sizeof(json) - length,
                           "\"%s\":{\"value\":%s},", properties[i].name, value);
        if (written < 0 || (size_t)written >= sizeof(json) - length) return false;
        length += (size_t)written;
    }
    written = snprintf(json + length, sizeof(json) - length,
                       "\"buzzer_active\":{\"value\":%s}}}", buzzer_active ? "true" : "false");
    if (written < 0 || (size_t)written >= sizeof(json) - length) return false;
    return publish(POST_TOPIC, json);
}

static bool report(void)
{
    DHT11_Data_TypeDef d;
    char samples[128] = {0};
    int written;
    if (Read_DHT11(&d)) {
        last_temp = d.temp_int * 10u + d.temp_deci;
        last_humidity = d.humi_int * 10u + d.humi_deci;
        have_sample = true;
        update_alarm();
        printf("DHT11: temperature=%u.%u C, humidity=%u.%u %%RH\r\n",
               last_temp / 10u, last_temp % 10u, last_humidity / 10u, last_humidity % 10u);
        written = snprintf(samples, sizeof(samples),
            "\"CurrentTemperature\":{\"value\":%u.%u},\"CurrentHumidity\":{\"value\":%u.%u},",
            last_temp/10u, last_temp%10u, last_humidity/10u, last_humidity%10u);
        if (written < 0 || (size_t)written >= sizeof(samples)) return false;
    } else {
        printf("DHT11 read failed\r\n");
    }
    /* A QoS 0 settings post can be lost. Repeat current LED states in the
       normal five-second report, even if the sensor failed. Never replay a command. */
    written = snprintf(json, sizeof(json),
        "{\"id\":\"%lu\",\"params\":{%s\"temp_threshold\":{\"value\":%u.%u},"
        "\"led_1\":{\"value\":%s},\"led_2\":{\"value\":%s},\"led_3\":{\"value\":%s}}}",
        ++post_id, samples, settings[TEMP_MAX]/10u, settings[TEMP_MAX]%10u,
        settings[LED_1] ? "true" : "false", settings[LED_2] ? "true" : "false",
        settings[LED_3] ? "true" : "false");
    if (written < 0 || (size_t)written >= sizeof(json)) return false;
    return publish(POST_TOPIC,json);
}

/* Direct children only; nested properties cannot override top-level fields. */
static int member(const char *s, const jsmntok_t *t, int count, int object, const char *key)
{
    int i, value;
    if (object < 0 || t[object].type != JSMN_OBJECT) return -1;
    for (i=object+1; i+1<count && t[i].start<t[object].end;) {
        value=i+1;
        if (t[i].type != JSMN_STRING || t[i].size != 1) return -1;
        if ((size_t)(t[i].end-t[i].start)==strlen(key)
            && !memcmp(s+t[i].start,key,strlen(key))) return value;
        i=value+1;
        while (i<count && t[i].start<t[value].end) ++i;
    }
    return -1;
}

static bool setting_value(enum setting property, const char *s, const jsmntok_t *token,
                          uint16_t *result)
{
    enum value_type type = properties[property].type;
    unsigned limit = properties[property].max;
    unsigned scale = type == TENTHS ? 10u : 1u;
    unsigned whole = 0, fraction = 0;
    int i = 0, n = token->end - token->start;
    s += token->start;

    if (type == BOOLEAN) {
        if (token->type != JSMN_PRIMITIVE) return false;
        if (n == 4 && !memcmp(s, "true", 4)) { *result = 1; return true; }
        if (n == 5 && !memcmp(s, "false", 5)) { *result = 0; return true; }
        return false;
    }
    if (token->type != JSMN_PRIMITIVE &&
        !(property == TEMP_MAX && token->type == JSMN_STRING)) return false;

    if (!n || s[0] < '0' || s[0] > '9') return false;
    while (i < n && s[i] >= '0' && s[i] <= '9') {
        whole = whole * 10u + (unsigned)(s[i++] - '0');
        if (whole > limit / scale) return false;
    }
    if (i < n && type == TENTHS) {
        if (s[i++] != '.' || i == n || s[i] < '0' || s[i] > '9') return false;
        fraction = (unsigned)(s[i++] - '0');
        while (i < n && s[i] == '0') ++i;
    }
    if (i != n || whole * scale + fraction > limit) return false;
    *result = (uint16_t)(whole * scale + fraction);
    return true;
}

/* Apply a batch only if every value and both resulting alarm ranges are valid. */
static bool apply_settings(const char *s, const jsmntok_t *tokens, int count, int params)
{
    uint16_t next[SETTING_COUNT];
    int i, found = 0;

    if (params < 0 || tokens[params].type != JSMN_OBJECT || tokens[params].size == 0)
        return false;
    memcpy(next, settings, sizeof(next));
    for (i = 0; i < SETTING_COUNT; ++i) {
        int value = member(s, tokens, count, params, properties[i].name);
        if (value < 0) continue;
        if (!setting_value((enum setting)i, s, &tokens[value], &next[i])) return false;
        ++found;
    }
    if (found != tokens[params].size || next[TEMP_MIN] > next[TEMP_MAX] ||
        next[HUMIDITY_MIN] > next[HUMIDITY_MAX]) return false;

    memcpy(settings, next, sizeof(settings));
    LED1(settings[LED_1] ? ON : OFF);
    LED2(settings[LED_2] ? ON : OFF);
    LED3(settings[LED_3] ? ON : OFF);
    update_alarm();
    settings_due = true;
    return true;
}

static bool set_property(const char *s, size_t len)
{
    static jsmntok_t t[40];
    jsmn_parser parser;
    int count,id,params,i,n;
    char request_id[14];
    bool valid;
    jsmn_init(&parser);
    count=jsmn_parse(&parser,s,len,t,sizeof(t)/sizeof(t[0]));
    if (count<1) return true;
    id=member(s,t,count,0,"id");
    if (id<0 || t[id].type!=JSMN_STRING) return true;
    n=t[id].end-t[id].start;
    if (n<1 || n>13) return true;
    for (i=0;i<n;++i) {
        char c=s[t[id].start+i];
        if (c<'0' || c>'9') return true;
        request_id[i]=c;
    }
    request_id[n]=0;
    params=member(s,t,count,0,"params");
    valid=apply_settings(s,t,count,params);
    printf("OneNET property set: %s (id=%s)\r\n", valid ? "applied" : "rejected", request_id);
    sprintf(json,"{\"id\":\"%s\",\"code\":%u,\"msg\":\"%s\"}",
            request_id,valid?200u:400u,valid?"success":"invalid property");
    return publish(REPLY_TOPIC,json);
}

static bool handle_frame(uint8_t type, const uint8_t *body, size_t n)
{
    size_t topic_len;
    if (state==WAIT_CONNECT) {
        if (type!=0x20 || n!=2 || body[0]!=0 || body[1]!=0) {
            if (type==0x20 && n==2) printf("CONNACK refused: %u\r\n",body[1]);
            return false;
        }
        state=WAIT_SUBSCRIBE;
        return subscribe();
    }
    if (state==WAIT_SUBSCRIBE) {
        if (type!=0x90 || n!=3 || body[0]!=0 || body[1]!=1 || body[2]!=0) return false;
        state=ONLINE;
        settings_due=true;
        printf("OneNET online, subscribed\r\n");
        return true;
    }
    if (type==0xd0 && n==0) { ping_pending=false; return true; }
    if ((type & 0xfe)!=0x30 || n<2) return false;
    topic_len=(size_t)body[0]*256u+body[1];
    if (topic_len>n-2) return false;
    if (topic_len!=sizeof(SET_TOPIC)-1 || memcmp(body+2,SET_TOPIC,topic_len)) return true;
    return set_property((const char *)body+2+topic_len,n-2-topic_len);
}

/* Keep partial frames between UART idle interrupts. Consume coalesced packets in order. */
static bool poll_rx(void)
{
    size_t n, header, remaining, total;
    uint32_t mask=__get_PRIMASK();
    bool overflow;
    __disable_irq();
    n=strEsp8266_Fram_Record.InfBit.FramLength;
    overflow=esp_rx_overflow || n>sizeof(rx)-received;
    if (!overflow) memcpy(rx+received,strEsp8266_Fram_Record.Data_RX_BUF,n);
    strEsp8266_Fram_Record.InfAll=0;
    esp_rx_overflow=0;
    __set_PRIMASK(mask);
    if (overflow) return false;
    received+=n;
    while (received>=2) {
        header=2;
        remaining=rx[1]&127u;
        if (rx[1]&128u) {
            if (received<3) return true;
            if ((rx[2]&128u) || !rx[2]) return false;
            remaining+=(size_t)rx[2]*128u;
            header=3;
        }
        total=header+remaining;
        if (total>sizeof(rx)) return false;
        if (received<total) break;
        if (!handle_frame(rx[0],rx+header,remaining)) return false;
        received-=total;
        memmove(rx,rx+total,received);
    }
    return true;
}

static bool start_tcp(void)
{
    macESP8266_CH_ENABLE();
    ESP8266_Rst();
    if (!ESP8266_AT_Test() || !ESP8266_Cmd("ATE0","OK",NULL,500)
        || !ESP8266_Net_Mode_Choose(STA) || !ESP8266_JoinAP(WIFI_SSID,WIFI_PASSWORD)
        || !ESP8266_Enable_MultipleId(DISABLE)
        || !ESP8266_Link_Server(enumTCP,ONENET_HOST,ONENET_PORT,Single_ID_0)
        || !ESP8266_UnvarnishSend()) return false;
    NVIC_DisableIRQ(macESP8266_USART_IRQ);
    strEsp8266_Fram_Record.InfAll=0;
    esp_rx_overflow=0;
    NVIC_EnableIRQ(macESP8266_USART_IRQ);
    return true;
}

static void run_session(void)
{
    uint32_t handshake, sampled, ping_time;
    bool first_sample = true;
    received=0;
    state=WAIT_CONNECT;
    ping_pending=false;
    if (!start_tcp() || !send_connect()) return;
    handshake=sampled=ping_time=CPU_TS_TmrRd();
    while (poll_rx()) {
        if (state!=ONLINE) {
            if (elapsed(handshake,10)) return;
        } else {
            if (first_sample || elapsed(sampled,5)) {
                first_sample=false;
                sampled=CPU_TS_TmrRd();
                if (!report()) return;
            }
            if (settings_due) {
                settings_due=false;
                if (!report_settings()) return;
            }
            if (elapsed(ping_time,10)) {
                if (ping_pending) return;
                used=3;
                send_frame(0xc0);
                ping_time=CPU_TS_TmrRd();
                ping_pending=true;
            }
        }
        Delay_ms(2);
    }
}

void OneNET_Run(void)
{
    if (!WIFI_SSID[0] || !ONENET_TOKEN[0] || sizeof(WIFI_SSID)>33
        || sizeof(WIFI_PASSWORD)>65) {
        printf("Configure Wi-Fi and OneNET device token in onenet_config.h\r\n");
        for (;;) { Delay_ms(500); }
    }
    for (;;) {
        run_session();
        printf("OneNET disconnected; retrying\r\n");
        macESP8266_CH_DISABLE();
        Delay_ms(2000);
    }
}
