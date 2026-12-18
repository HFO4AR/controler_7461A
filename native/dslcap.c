/*
 * dslcap.c —— DreamSourceLab 逻辑分析仪（DSLogic Plus 等）的精简 C 接口。
 *
 * 把 DSView 官方 libsigrok4DSL 包一层：Python 通过 ctypes 调用，不需要 GVariant。
 * 采集数据（LA_CROSS_DATA：每个已启用通道依次 8 字节 = 64 个样本，循环排列，
 * 小端、低位在前）在回调里直接转换为“每通道初值 + 跳变样本序号”，供网页显示与协议解码。
 *
 * 与 libsigrok4DSL 一起编译成 native/build/libdslcap.so（见 tools/build_dslogic.sh）。
 * 本文件随本项目发布；libsigrok4DSL 为 GPLv3（DreamSourceLab / sigrok）。
 */
#include <glib.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
#include <time.h>
#include "libsigrok-internal.h"

#define DSLC_MAXCH 32
#define DSLC_API __attribute__((visibility("default")))

typedef struct {
    uint64_t *v;
    uint64_t n, cap;
} vec_t;

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;
static int g_inited = 0;
static char g_err[512];
static char g_msg[256];          /* 最近一次事件/状态说明 */

/* 采集状态 */
static vec_t g_edges[DSLC_MAXCH];
static uint8_t g_init[DSLC_MAXCH], g_last[DSLC_MAXCH], g_seen[DSLC_MAXCH];
static int g_en[DSLC_MAXCH];
static int g_nen = 0;
static uint8_t g_frag[8];
static int g_fraglen = 0;
static uint64_t g_words = 0;      /* 已处理的字数（每字 = 一个通道的 64 个样本） */
static uint64_t g_tail_after = UINT64_MAX;  /* 处理完这么多个完整字后，最后一块每通道只有 g_tail_bytes 字节 */
static int g_tail_bytes = 8;
static uint64_t g_bytes = 0;
static uint64_t g_limit = 0;
static uint64_t g_max_edges = 50000000ULL;
static int g_overflow = 0, g_hw_overflow = 0, g_data_error = 0;
static int g_running = 0, g_done = 0, g_end_reason = 0;
static int64_t g_trig = -1;

/* ------------------------------------------------------------------ */
static void set_err(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void set_err(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_err, sizeof(g_err), fmt, ap);
    va_end(ap);
}

static void vec_free_all(void)
{
    for (int i = 0; i < DSLC_MAXCH; i++) {
        g_free(g_edges[i].v);
        g_edges[i].v = NULL;
        g_edges[i].n = g_edges[i].cap = 0;
    }
}

static inline void push_edge(int c, uint64_t pos)
{
    vec_t *e = &g_edges[c];
    if (e->n >= g_max_edges) {
        g_overflow = 1;
        return;
    }
    if (e->n == e->cap) {
        uint64_t nc = e->cap ? e->cap * 2 : 4096;
        if (nc > g_max_edges)
            nc = g_max_edges;
        uint64_t *nv = g_try_realloc(e->v, nc * sizeof(uint64_t));
        if (!nv) {
            g_overflow = 1;
            return;
        }
        e->v = nv;
        e->cap = nc;
    }
    e->v[e->n++] = pos;
}

/* 处理一个通道的 64 个样本（一个 uint64，第 i 位 = 第 i 个样本） */
static void process_word(uint64_t w)
{
    uint64_t k = g_words++;
    int slot = (int)(k % (uint64_t)g_nen);
    uint64_t base = (k / (uint64_t)g_nen) * 64;
    int c = g_en[slot];

    if (base >= g_limit)
        return;
    if (!g_seen[c]) {
        g_seen[c] = 1;
        g_init[c] = (uint8_t)(w & 1);
        g_last[c] = (uint8_t)(w & 1);
    }
    uint64_t prev = g_last[c];
    uint64_t diff = w ^ ((w << 1) | prev);   /* 第 i 位：样本 i 与样本 i-1 不同 */
    g_last[c] = (uint8_t)(w >> 63);
    while (diff) {
        int b = __builtin_ctzll(diff);
        uint64_t pos = base + (uint64_t)b;
        if (pos >= g_limit)
            break;
        push_edge(c, pos);
        diff &= diff - 1;
    }
}

/* 当前这一块每个通道占多少字节：正常 8；演示设备最后一包按 limit/8 截断，可能不足 8 */
static inline int chunk_size(void)
{
    return g_words >= g_tail_after ? g_tail_bytes : 8;
}

static void feed_bytes(const uint8_t *p, uint64_t len)
{
    g_bytes += len;
    if (g_nen <= 0)
        return;
    while (len) {
        int cs = chunk_size();
        if (g_fraglen == 0 && cs == 8 && len >= 8) {
            uint64_t w;
            memcpy(&w, p, 8);
            process_word(w);
            p += 8;
            len -= 8;
            continue;
        }
        g_frag[g_fraglen++] = *p++;
        len--;
        if (g_fraglen >= cs) {
            uint64_t w = 0;
            memcpy(&w, g_frag, (size_t)cs);   /* 不足 8 字节时高位补 0，超出 limit 的样本会被丢弃 */
            process_word(w);
            g_fraglen = 0;
        }
    }
}

/* ------------------------------------------------------------------ */
static void on_datafeed(const struct sr_dev_inst *sdi, const struct sr_datafeed_packet *packet)
{
    (void)sdi;
    if (!packet)
        return;
    switch (packet->type) {
    case SR_DF_TRIGGER: {
        const struct ds_trigger_pos *t = packet->payload;
        if (packet->status == SR_PKT_OK && t && (t->status & 0x01))
            g_trig = (int64_t)t->real_pos;
        break;
    }
    case SR_DF_LOGIC: {
        const struct sr_datafeed_logic *l = packet->payload;
        if (!l || !l->data)
            break;
        if (l->format != LA_CROSS_DATA) {
            g_data_error = 2;
            break;
        }
        if (l->data_error)
            g_data_error = 1;
        feed_bytes((const uint8_t *)l->data, l->length);
        break;
    }
    case SR_DF_OVERFLOW:
        g_hw_overflow = 1;
        break;
    case SR_DF_END:
        pthread_mutex_lock(&g_mu);
        g_done = 1;
        pthread_cond_broadcast(&g_cv);
        pthread_mutex_unlock(&g_mu);
        break;
    default:
        break;
    }
}

static void on_event(int event)
{
    pthread_mutex_lock(&g_mu);
    switch (event) {
    case DS_EV_COLLECT_TASK_END:
        g_end_reason = 1;
        g_done = 1;
        break;
    case DS_EV_COLLECT_TASK_END_BY_ERROR:
        g_end_reason = 2;
        g_done = 1;
        snprintf(g_msg, sizeof(g_msg), "采集出错结束");
        break;
    case DS_EV_COLLECT_TASK_END_BY_DETACHED:
        g_end_reason = 3;
        g_done = 1;
        snprintf(g_msg, sizeof(g_msg), "设备在采集过程中被拔出");
        break;
    case DS_EV_DEVICE_SPEED_NOT_MATCH:
        snprintf(g_msg, sizeof(g_msg), "USB 速度不匹配：请把设备接到 USB 高速（2.0/3.0）口");
        break;
    case DS_EV_CURRENT_DEVICE_DETACH:
        snprintf(g_msg, sizeof(g_msg), "当前设备已断开");
        break;
    case DS_EV_NEW_DEVICE_ATTACH:
        snprintf(g_msg, sizeof(g_msg), "检测到新设备接入");
        break;
    default:
        break;
    }
    pthread_cond_broadcast(&g_cv);
    pthread_mutex_unlock(&g_mu);
}

/* ------------------------------------------------------------------ */
/* GVariant 小工具 */
static int get_u64(int key, uint64_t *out)
{
    GVariant *v = NULL;
    if (ds_get_actived_device_config(NULL, NULL, key, &v) != SR_OK || !v)
        return 0;
    int ok = 1;
    if (g_variant_is_of_type(v, G_VARIANT_TYPE_UINT64))
        *out = g_variant_get_uint64(v);
    else if (g_variant_is_of_type(v, G_VARIANT_TYPE_INT16))
        *out = (uint64_t)g_variant_get_int16(v);
    else if (g_variant_is_of_type(v, G_VARIANT_TYPE_UINT32))
        *out = g_variant_get_uint32(v);
    else
        ok = 0;
    g_variant_unref(v);
    return ok;
}

static int get_i16(int key, int *out)
{
    GVariant *v = NULL;
    if (ds_get_actived_device_config(NULL, NULL, key, &v) != SR_OK || !v)
        return 0;
    int ok = 1;
    if (g_variant_is_of_type(v, G_VARIANT_TYPE_INT16))
        *out = g_variant_get_int16(v);
    else if (g_variant_is_of_type(v, G_VARIANT_TYPE_BOOLEAN))
        *out = g_variant_get_boolean(v);
    else
        ok = 0;
    g_variant_unref(v);
    return ok;
}

static int get_double(int key, double *out)
{
    GVariant *v = NULL;
    if (ds_get_actived_device_config(NULL, NULL, key, &v) != SR_OK || !v)
        return 0;
    int ok = g_variant_is_of_type(v, G_VARIANT_TYPE_DOUBLE);
    if (ok)
        *out = g_variant_get_double(v);
    g_variant_unref(v);
    return ok;
}

static int set_cfg(int key, GVariant *v)
{
    int r = ds_set_actived_device_config(NULL, NULL, key, v);
    if (r != SR_OK)
        set_err("设置参数失败（key=%d, code=%d）", key, r);
    return r;
}

static void json_str(GString *s, const char *v)
{
    g_string_append_c(s, '"');
    for (const char *p = v ? v : ""; *p; p++) {
        unsigned char c = (unsigned char)*p;
        if (c == '"' || c == '\\')
            g_string_append_printf(s, "\\%c", c);
        else if (c < 0x20)
            g_string_append_printf(s, "\\u%04x", c);
        else
            g_string_append_c(s, (char)c);
    }
    g_string_append_c(s, '"');
}

static int copy_out(GString *s, char *buf, int buflen)
{
    int need = (int)s->len + 1;
    if (buf && buflen >= need)
        memcpy(buf, s->str, need);
    g_string_free(s, TRUE);
    return need;      /* 缓冲区不够时返回需要的长度 */
}

static void list_items_json(GString *s, int key)
{
    GVariant *v = NULL;
    g_string_append_c(s, '[');
    if (ds_get_actived_device_config_list(NULL, key, &v) == SR_OK && v) {
        if (g_variant_is_of_type(v, G_VARIANT_TYPE_UINT64)) {
            const struct sr_list_item *it = (const struct sr_list_item *)(uintptr_t)g_variant_get_uint64(v);
            int first = 1;
            for (; it && it->id >= 0 && it->name; it++) {
                if (!first)
                    g_string_append_c(s, ',');
                first = 0;
                g_string_append_printf(s, "{\"id\":%d,\"name\":", it->id);
                json_str(s, it->name);
                g_string_append_c(s, '}');
            }
        }
        g_variant_unref(v);
    }
    g_string_append_c(s, ']');
}

static void samplerates_json(GString *s)
{
    GVariant *v = NULL, *arr = NULL;
    g_string_append_c(s, '[');
    if (ds_get_actived_device_config_list(NULL, SR_CONF_SAMPLERATE, &v) == SR_OK && v) {
        if (g_variant_is_of_type(v, G_VARIANT_TYPE("a{sv}")))
            arr = g_variant_lookup_value(v, "samplerates", G_VARIANT_TYPE("at"));
        if (arr) {
            gsize n = 0;
            const uint64_t *r = g_variant_get_fixed_array(arr, &n, sizeof(uint64_t));
            for (gsize i = 0; i < n; i++)
                g_string_append_printf(s, "%s%" G_GUINT64_FORMAT, i ? "," : "", r[i]);
            g_variant_unref(arr);
        }
        g_variant_unref(v);
    }
    g_string_append_c(s, ']');
}

static struct sr_dev_inst *active_sdi(void)
{
    struct ds_device_full_info info;
    if (ds_get_actived_device_info(&info) != SR_OK)
        return NULL;
    return info.di;
}

/* ------------------------------------------------------------------ */
/* 公共接口 */
DSLC_API const char *dslc_last_error(void) { return g_err; }
DSLC_API const char *dslc_last_message(void) { return g_msg; }

DSLC_API int dslc_init(const char *res_dir, const char *user_dir, int log_level)
{
    if (g_inited)
        return 0;
    g_err[0] = g_msg[0] = '\0';
    ds_log_level(log_level);
    ds_set_firmware_resource_dir(res_dir);
    ds_set_user_data_dir(user_dir ? user_dir : res_dir);
    int r = ds_lib_init();
    if (r != SR_OK && r != SR_ERR_HAVE_DONE) {
        set_err("libsigrok4DSL 初始化失败（code=%d）", r);
        return r;
    }
    ds_set_event_callback(on_event);
    ds_set_datafeed_callback(on_datafeed);
    g_inited = 1;
    return 0;
}

DSLC_API int dslc_exit(void)
{
    if (!g_inited)
        return 0;
    if (ds_is_collecting())
        ds_stop_collect();
    ds_lib_exit();
    vec_free_all();
    g_inited = 0;
    return 0;
}

/* 设备列表 JSON：[{"index":0,"name":"...","handle":"...","demo":true}] */
DSLC_API int dslc_list(char *buf, int buflen)
{
    struct ds_device_base_info *list = NULL;
    int n = 0;
    GString *s = g_string_new("[");
    if (g_inited && ds_get_device_list(&list, &n) == SR_OK && list) {
        for (int i = 0; i < n; i++) {
            const char *nm = list[i].name;
            int demo = (strstr(nm, "Demo") != NULL || strstr(nm, "demo") != NULL || strstr(nm, "Virtual") != NULL);
            g_string_append_printf(s, "%s{\"index\":%d,\"handle\":\"%llx\",\"name\":", i ? "," : "", i,
                                   (unsigned long long)list[i].handle);
            json_str(s, nm);
            g_string_append_printf(s, ",\"demo\":%s}", demo ? "true" : "false");
        }
        g_free(list);
    }
    g_string_append_c(s, ']');
    return copy_out(s, buf, buflen);
}

DSLC_API int dslc_reload(void)
{
    if (!g_inited)
        return -1;
    return ds_reload_device_list();
}

/* 打开设备；返回 0 成功。打开失败时库会自动切回别的设备，这里检查实际激活的是谁 */
DSLC_API int dslc_open(int index)
{
    struct ds_device_base_info *list = NULL;
    int n = 0;
    if (!g_inited) {
        set_err("库未初始化");
        return -1;
    }
    if (ds_get_device_list(&list, &n) != SR_OK || !list || index < 0 || index >= n) {
        g_free(list);
        set_err("没有序号为 %d 的设备", index);
        return -2;
    }
    ds_device_handle h = list[index].handle;
    char name[160];
    snprintf(name, sizeof(name), "%s", list[index].name);
    g_free(list);
    int r = ds_active_device(h);
    struct ds_device_full_info info;
    if (ds_get_actived_device_info(&info) != SR_OK || info.handle != h) {
        set_err("打开设备“%s”失败（code=%d，last=%d）", name, r, ds_get_last_error());
        return -3;
    }
    if (r != SR_OK) {
        set_err("打开设备“%s”失败（code=%d）", name, r);
        return r;
    }
    /* 逻辑分析模式 */
    if (info.di && info.di->mode != LOGIC)
        set_cfg(SR_CONF_DEVICE_MODE, g_variant_new_int16(LOGIC));
    return 0;
}

DSLC_API int dslc_init_status(void)
{
    int st = 0;
    if (ds_get_actived_device_init_status(&st) != SR_OK)
        return -1;
    return st;
}

DSLC_API int dslc_close(void)
{
    if (ds_is_collecting())
        ds_stop_collect();
    return ds_release_actived_device();
}

DSLC_API int dslc_info(char *buf, int buflen)
{
    struct ds_device_full_info info;
    GString *s = g_string_new("{");
    if (!g_inited || ds_get_actived_device_info(&info) != SR_OK) {
        g_string_append(s, "\"active\":false}");
        return copy_out(s, buf, buflen);
    }
    struct sr_dev_inst *sdi = info.di;
    const char *types[] = {"unknown", "demo", "file", "usb", "serial"};
    g_string_append(s, "\"active\":true,\"name\":");
    json_str(s, info.name);
    g_string_append(s, ",\"driver\":");
    json_str(s, info.driver_name);
    g_string_append_printf(s, ",\"dev_type\":\"%s\",\"mode\":%d",
                           (info.dev_type >= 0 && info.dev_type <= 4) ? types[info.dev_type] : "unknown",
                           sdi ? sdi->mode : -1);
    g_string_append(s, ",\"channels\":[");
    int first = 1;
    for (GSList *l = sdi ? sdi->channels : NULL; l; l = l->next) {
        struct sr_channel *ch = l->data;
        if (ch->type != SR_CHANNEL_LOGIC)
            continue;
        g_string_append_printf(s, "%s{\"index\":%d,\"enabled\":%s,\"name\":", first ? "" : ",",
                               ch->index, ch->enabled ? "true" : "false");
        json_str(s, ch->name);
        g_string_append_c(s, '}');
        first = 0;
    }
    g_string_append_c(s, ']');
    uint64_t u;
    int i;
    double d;
    if (get_u64(SR_CONF_SAMPLERATE, &u))
        g_string_append_printf(s, ",\"samplerate\":%" G_GUINT64_FORMAT, u);
    if (get_u64(SR_CONF_LIMIT_SAMPLES, &u))
        g_string_append_printf(s, ",\"limit_samples\":%" G_GUINT64_FORMAT, u);
    if (get_u64(SR_CONF_HW_DEPTH, &u))
        g_string_append_printf(s, ",\"hw_depth\":%" G_GUINT64_FORMAT, u);
    if (get_u64(SR_CONF_MAX_DSO_SAMPLERATE, &u) && info.dev_type == DEV_TYPE_USB)
        g_string_append_printf(s, ",\"max_samplerate\":%" G_GUINT64_FORMAT, u);
    if (get_i16(SR_CONF_OPERATION_MODE, &i))
        g_string_append_printf(s, ",\"op_mode\":%d", i);
    if (get_i16(SR_CONF_CHANNEL_MODE, &i))
        g_string_append_printf(s, ",\"ch_mode\":%d", i);
    if (get_i16(SR_CONF_TOTAL_CH_NUM, &i))
        g_string_append_printf(s, ",\"total_ch_num\":%d", i);
    if (get_i16(SR_CONF_VLD_CH_NUM, &i))
        g_string_append_printf(s, ",\"vld_ch_num\":%d", i);
    if (get_i16(SR_CONF_FILTER, &i))
        g_string_append_printf(s, ",\"filter\":%d", i);
    if (get_i16(SR_CONF_STREAM, &i))
        g_string_append_printf(s, ",\"stream\":%s", i ? "true" : "false");
    if (info.dev_type == DEV_TYPE_USB && get_double(SR_CONF_VTH, &d))
        g_string_append_printf(s, ",\"vth\":%.3f", d);
    g_string_append(s, ",\"samplerates\":");
    samplerates_json(s);
    if (info.dev_type == DEV_TYPE_USB) {
        g_string_append(s, ",\"op_modes\":");
        list_items_json(s, SR_CONF_OPERATION_MODE);
        g_string_append(s, ",\"ch_modes\":");
        list_items_json(s, SR_CONF_CHANNEL_MODE);
    }
    g_string_append_c(s, '}');
    return copy_out(s, buf, buflen);
}

DSLC_API int dslc_set_samplerate(uint64_t v) { return set_cfg(SR_CONF_SAMPLERATE, g_variant_new_uint64(v)); }
DSLC_API int dslc_set_limit(uint64_t v) { return set_cfg(SR_CONF_LIMIT_SAMPLES, g_variant_new_uint64(v)); }
DSLC_API int dslc_set_vth(double v) { return set_cfg(SR_CONF_VTH, g_variant_new_double(v)); }
DSLC_API int dslc_set_op_mode(int v) { return set_cfg(SR_CONF_OPERATION_MODE, g_variant_new_int16((gint16)v)); }
DSLC_API int dslc_set_ch_mode(int v) { return set_cfg(SR_CONF_CHANNEL_MODE, g_variant_new_int16((gint16)v)); }
DSLC_API int dslc_set_filter(int v) { return set_cfg(SR_CONF_FILTER, g_variant_new_int16((gint16)v)); }

DSLC_API int dslc_enable_channel(int index, int enable)
{
    int r = ds_enable_device_channel_index(index, enable ? TRUE : FALSE);
    if (r != SR_OK)
        set_err("设置通道 %d 失败（code=%d）", index, r);
    return r;
}

/* type: 'X' 关闭；'R' 上升沿；'F' 下降沿；'1' 高；'0' 低；'C' 任意边沿。pos：触发位置百分比 */
DSLC_API int dslc_set_trigger(int enable, int channel, int type, int pos)
{
    ds_trigger_reset();
    if (!enable || type == 'X')
        return 0;
    if (pos < 0)
        pos = 0;
    if (pos > 100)
        pos = 100;
    ds_trigger_set_mode(SIMPLE_TRIGGER);
    ds_trigger_set_pos((uint16_t)pos);
    ds_trigger_probe_set((uint16_t)channel, (unsigned char)type, 'X');
    ds_trigger_set_en(1);
    return 0;
}

static void reset_capture(void)
{
    vec_free_all();
    memset(g_init, 0, sizeof(g_init));
    memset(g_last, 0, sizeof(g_last));
    memset(g_seen, 0, sizeof(g_seen));
    g_fraglen = 0;
    g_words = g_bytes = 0;
    g_tail_after = UINT64_MAX;
    g_tail_bytes = 8;
    g_overflow = g_hw_overflow = g_data_error = 0;
    g_done = 0;
    g_end_reason = 0;
    g_trig = -1;
    g_msg[0] = '\0';
}

DSLC_API void dslc_set_max_edges(uint64_t n) { g_max_edges = n ? n : 50000000ULL; }

DSLC_API int dslc_start(void)
{
    struct sr_dev_inst *sdi = active_sdi();
    if (!sdi) {
        set_err("没有已打开的设备");
        return -1;
    }
    if (ds_is_collecting()) {
        set_err("设备正在采集");
        return -2;
    }
    reset_capture();
    g_nen = 0;
    for (GSList *l = sdi->channels; l && g_nen < DSLC_MAXCH; l = l->next) {
        struct sr_channel *ch = l->data;
        if (ch->type == SR_CHANNEL_LOGIC && ch->enabled && ch->index < DSLC_MAXCH)
            g_en[g_nen++] = ch->index;
    }
    if (g_nen == 0) {
        set_err("没有启用的通道");
        return -3;
    }
    /* 通道按序号升序排列（与硬件输出顺序一致） */
    for (int a = 1; a < g_nen; a++)
        for (int b = a; b > 0 && g_en[b - 1] > g_en[b]; b--) {
            int t = g_en[b];
            g_en[b] = g_en[b - 1];
            g_en[b - 1] = t;
        }
    uint64_t lim = 0;
    g_limit = get_u64(SR_CONF_LIMIT_SAMPLES, &lim) && lim ? lim : UINT64_MAX;
    /* 硬件把样本数向上对齐到整块（SAMPLES_ALIGN），演示设备则在最后一包按 limit/8 字节截断 */
    if (sdi->dev_type == DEV_TYPE_DEMO && g_limit != UINT64_MAX && (g_limit / 8) % 8) {
        g_tail_after = (g_limit / 8 / 8) * (uint64_t)g_nen;
        g_tail_bytes = (int)((g_limit / 8) % 8);
    }
    g_running = 1;
    int r = ds_start_collect();
    if (r != SR_OK) {
        g_running = 0;
        set_err("启动采集失败（code=%d，last=%d）", r, ds_get_last_error());
        return r;
    }
    return 0;
}

/* 等待采集结束：返回 1 已结束，0 超时，<0 错误 */
DSLC_API int dslc_wait(int timeout_ms)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    ts.tv_sec += timeout_ms / 1000;
    ts.tv_nsec += (long)(timeout_ms % 1000) * 1000000L;
    if (ts.tv_nsec >= 1000000000L) {
        ts.tv_sec++;
        ts.tv_nsec -= 1000000000L;
    }
    pthread_mutex_lock(&g_mu);
    while (!g_done) {
        if (pthread_cond_timedwait(&g_cv, &g_mu, &ts) != 0)
            break;
    }
    int done = g_done;
    pthread_mutex_unlock(&g_mu);
    if (done) {
        /* 等采集线程真正退出 */
        for (int i = 0; i < 200 && ds_is_collecting(); i++)
            g_usleep(10000);
        g_running = 0;
    }
    return done ? 1 : 0;
}

DSLC_API int dslc_stop(void)
{
    if (ds_is_collecting())
        ds_stop_collect();
    pthread_mutex_lock(&g_mu);
    g_done = 1;
    pthread_cond_broadcast(&g_cv);
    pthread_mutex_unlock(&g_mu);
    g_running = 0;
    return 0;
}

DSLC_API int dslc_is_collecting(void) { return ds_is_collecting(); }

/* 采集结果摘要 JSON */
DSLC_API int dslc_result(char *buf, int buflen)
{
    GString *s = g_string_new("{");
    uint64_t samples = g_nen ? g_bytes * 8 / (uint64_t)g_nen : 0;
    if (g_limit != UINT64_MAX && samples > g_limit)
        samples = g_limit;
    g_string_append_printf(s, "\"samples\":%" G_GUINT64_FORMAT ",\"bytes\":%" G_GUINT64_FORMAT
                           ",\"trigger_pos\":%" G_GINT64_FORMAT ",\"overflow\":%s,\"hw_overflow\":%s"
                           ",\"data_error\":%d,\"end_reason\":%d,\"done\":%s,\"message\":",
                           samples, g_bytes, g_trig, g_overflow ? "true" : "false",
                           g_hw_overflow ? "true" : "false", g_data_error, g_end_reason,
                           g_done ? "true" : "false");
    json_str(s, g_msg);
    g_string_append(s, ",\"channels\":[");
    for (int i = 0; i < g_nen; i++) {
        int c = g_en[i];
        g_string_append_printf(s, "%s{\"index\":%d,\"init\":%d,\"edges\":%" G_GUINT64_FORMAT "}",
                               i ? "," : "", c, g_init[c], g_edges[c].n);
    }
    g_string_append(s, "]}");
    return copy_out(s, buf, buflen);
}

DSLC_API uint64_t dslc_edge_count(int ch)
{
    if (ch < 0 || ch >= DSLC_MAXCH)
        return 0;
    return g_edges[ch].n;
}

/* 把通道 ch 的跳变位置复制到 out（最多 max 个），返回复制的个数 */
DSLC_API uint64_t dslc_copy_edges(int ch, uint64_t *out, uint64_t max)
{
    if (ch < 0 || ch >= DSLC_MAXCH || !out)
        return 0;
    uint64_t n = g_edges[ch].n < max ? g_edges[ch].n : max;
    if (n)
        memcpy(out, g_edges[ch].v, n * sizeof(uint64_t));
    return n;
}

DSLC_API int dslc_channel_init(int ch)
{
    if (ch < 0 || ch >= DSLC_MAXCH)
        return 0;
    return g_init[ch];
}

/* 测试用：用给定的启用通道列表把一段 LA_CROSS_DATA 转换成跳变（不需要设备） */
DSLC_API int dslc_test_feed(const int *channels, int nch, uint64_t limit, const uint8_t *data, uint64_t len)
{
    if (nch <= 0 || nch > DSLC_MAXCH)
        return -1;
    reset_capture();
    g_nen = nch;
    for (int i = 0; i < nch; i++)
        g_en[i] = channels[i];
    g_limit = limit ? limit : UINT64_MAX;
    feed_bytes(data, len);
    g_done = 1;
    return 0;
}

/* ------------------------------------------------------------------ */
/* 按名字设置/读取设备选项（对应 DSView「设备选项」对话框） */
typedef struct { const char *name; int key; char type; } opt_t;   /* b 布尔，i int16，u uint64，d double */
static const opt_t OPTS[] = {
    {"filter", SR_CONF_FILTER, 'i'},
    {"rle", SR_CONF_RLE_SUPPORT, 'b'},
    {"clock_type", SR_CONF_CLOCK_TYPE, 'b'},
    {"clock_edge", SR_CONF_CLOCK_EDGE, 'b'},
    {"buffer_option", SR_CONF_BUFFER_OPTIONS, 'i'},
    {"op_mode", SR_CONF_OPERATION_MODE, 'i'},
    {"ch_mode", SR_CONF_CHANNEL_MODE, 'i'},
    {"threshold", SR_CONF_THRESHOLD, 'i'},
    {"instant", SR_CONF_INSTANT, 'b'},
    {"samplerate", SR_CONF_SAMPLERATE, 'u'},
    {"limit", SR_CONF_LIMIT_SAMPLES, 'u'},
    {"vth", SR_CONF_VTH, 'd'},
    {NULL, 0, 0},
};

static const opt_t *find_opt(const char *name)
{
    for (const opt_t *o = OPTS; o->name; o++)
        if (name && strcmp(o->name, name) == 0)
            return o;
    return NULL;
}

static const char *opt_name(int key)
{
    for (const opt_t *o = OPTS; o->name; o++)
        if (o->key == key)
            return o->name;
    return NULL;
}

DSLC_API int dslc_set_option(const char *name, double value)
{
    const opt_t *o = find_opt(name);
    if (!o) {
        set_err("未知选项 %s", name ? name : "(null)");
        return -1;
    }
    GVariant *v;
    switch (o->type) {
    case 'b': v = g_variant_new_boolean(value != 0); break;
    case 'i': v = g_variant_new_int16((gint16)value); break;
    case 'u': v = g_variant_new_uint64((guint64)value); break;
    default:  v = g_variant_new_double(value); break;
    }
    return set_cfg(o->key, v);
}

/* 设备选项一览：支持哪些、当前值、各列表 */
DSLC_API int dslc_options(char *buf, int buflen)
{
    GString *s = g_string_new("{\"supported\":[");
    GVariant *v = NULL;
    int first = 1;
    if (g_inited && ds_get_actived_device_config_list(NULL, SR_CONF_DEVICE_OPTIONS, &v) == SR_OK && v) {
        if (g_variant_is_of_type(v, G_VARIANT_TYPE("ai"))) {
            gsize n = 0;
            const int32_t *keys = g_variant_get_fixed_array(v, &n, sizeof(int32_t));
            for (gsize i = 0; i < n; i++) {
                const char *nm = opt_name(keys[i]);
                if (!nm)
                    continue;
                g_string_append_printf(s, "%s", first ? "" : ",");
                json_str(s, nm);
                first = 0;
            }
        }
        g_variant_unref(v);
    }
    g_string_append_c(s, ']');
    if (g_inited) {
        int i;
        for (const opt_t *o = OPTS; o->name; o++) {
            if ((o->type == 'b' || o->type == 'i') && get_i16(o->key, &i)) {
                g_string_append_c(s, ',');
                json_str(s, o->name);
                if (o->type == 'b')
                    g_string_append_printf(s, ":%s", i ? "true" : "false");
                else
                    g_string_append_printf(s, ":%d", i);
            }
        }
        g_string_append(s, ",\"filter_list\":");
        list_items_json(s, SR_CONF_FILTER);
        g_string_append(s, ",\"buffer_list\":");
        list_items_json(s, SR_CONF_BUFFER_OPTIONS);
        g_string_append(s, ",\"threshold_list\":");
        list_items_json(s, SR_CONF_THRESHOLD);
        g_string_append(s, ",\"op_modes\":");
        list_items_json(s, SR_CONF_OPERATION_MODE);
    }
    g_string_append_c(s, '}');
    return copy_out(s, buf, buflen);
}

/* 采集状态：是否已触发、已采样本数（与 DSView 状态栏的“% Captured / Waiting for Trigger”一致） */
DSLC_API int dslc_status(char *buf, int buflen)
{
    GString *s = g_string_new("{");
    struct sr_status st;
    int ok = 0, triggered = 0;
    uint64_t captured = 0;
    int collecting = g_inited ? ds_is_collecting() : 0;
    memset(&st, 0, sizeof(st));
    if (collecting && ds_get_actived_device_status(&st, TRUE) == SR_OK) {
        ok = 1;
        triggered = st.trig_hit & 0x01;
        captured = (uint64_t)st.captured_cnt0 + ((uint64_t)st.captured_cnt1 << 8) +
                   ((uint64_t)st.captured_cnt2 << 16) + ((uint64_t)st.captured_cnt3 << 24) +
                   ((uint64_t)(st.trig_hit >> 2) << 32);
    }
    uint64_t received = g_nen ? g_bytes * 8 / (uint64_t)g_nen : 0;
    g_string_append_printf(s, "\"collecting\":%s,\"running\":%s,\"done\":%s,\"status_ok\":%s,"
                           "\"triggered\":%s,\"captured\":%" G_GUINT64_FORMAT ",\"received\":%" G_GUINT64_FORMAT
                           ",\"limit\":%" G_GUINT64_FORMAT ",\"trigger_pos\":%" G_GINT64_FORMAT ",\"message\":",
                           collecting ? "true" : "false", g_running ? "true" : "false", g_done ? "true" : "false",
                           ok ? "true" : "false", triggered ? "true" : "false", captured, received,
                           g_limit == UINT64_MAX ? 0 : g_limit, g_trig);
    json_str(s, g_msg);
    g_string_append_c(s, '}');
    return copy_out(s, buf, buflen);
}

/* ------------------------------------------------------------------ */
/* 完整触发（对应 DSView 触发面板：简单 / 高级多级 / 串行） */
/* pat：第 i 个字符对应通道 i（X 0 1 R F C）；转换为 DSView 的格式：高位通道在前、字符间空格 */
static void fmt_pattern(const char *pat, char *out)
{
    const int n = TriggerProbes;
    size_t len = pat ? strlen(pat) : 0;
    for (int j = 0; j < n; j++) {
        int ch = n - 1 - j;
        char c = (ch < (int)len) ? pat[ch] : 'X';
        if (c >= 'a' && c <= 'z')
            c = (char)(c - 32);
        if (!strchr("X01RFC", c) || c == 0)
            c = 'X';
        out[j * 2] = c;
        out[j * 2 + 1] = (j < n - 1) ? ' ' : '\0';
    }
}

/* mode：0 简单 1 高级 2 串行；stages：级数（1~16）；enable：0 时关闭触发 */
DSLC_API int dslc_trigger_setup(int mode, int pos, int stages, int enable)
{
    ds_trigger_reset();
    if (pos < 0)
        pos = 0;
    if (pos > 100)
        pos = 100;
    ds_trigger_set_pos((uint16_t)pos);
    ds_trigger_set_mode((uint16_t)mode);
    if (stages < 1)
        stages = 1;
    if (stages > TriggerStages)
        stages = TriggerStages;
    ds_trigger_set_stage((uint16_t)(stages - 1));
    ds_trigger_set_en(enable ? 1 : 0);
    return 0;
}

/* 简单触发：通道 ch 的条件（t0 为 X 0 1 R F C 的字符码） */
DSLC_API int dslc_trigger_probe(int ch, int t0, int t1)
{
    if (ch < 0 || ch >= MaxTriggerProbes) {
        set_err("触发通道 %d 无效", ch);
        return -1;
    }
    ds_trigger_probe_set((uint16_t)ch, (unsigned char)t0, (unsigned char)t1);
    return 0;
}

/* 高级 / 串行触发的一级。logic<0 时保持默认（与）。 */
DSLC_API int dslc_trigger_stage(int stage, const char *v0, const char *v1, int logic, int inv0, int inv1,
                                int count0, int count1)
{
    char a[TriggerProbes * 2 + 2], b[TriggerProbes * 2 + 2];
    if (stage < 0 || stage >= TriggerStages) {
        set_err("触发级 %d 无效", stage);
        return -1;
    }
    fmt_pattern(v0, a);
    fmt_pattern(v1, b);
    ds_trigger_stage_set_value((uint16_t)stage, TriggerProbes, a, b);
    if (logic >= 0)
        ds_trigger_stage_set_logic((uint16_t)stage, TriggerProbes, (unsigned char)logic);
    ds_trigger_stage_set_inv((uint16_t)stage, TriggerProbes, (unsigned char)(inv0 ? 1 : 0),
                             (unsigned char)(inv1 ? 1 : 0));
    ds_trigger_stage_set_count((uint16_t)stage, TriggerProbes, (uint32_t)(count0 < 0 ? 0 : count0),
                               (uint32_t)(count1 < 0 ? 0 : count1));
    return 0;
}

/* 读回当前触发设置（测试与诊断用） */
DSLC_API int dslc_trigger_dump(char *buf, int buflen)
{
    GString *s = g_string_new("{");
    extern struct ds_trigger *trigger;
    if (!trigger) {
        g_string_append(s, "\"inited\":false}");
        return copy_out(s, buf, buflen);
    }
    g_string_append_printf(s, "\"inited\":true,\"en\":%d,\"mode\":%d,\"pos\":%d,\"stages\":%d,\"simple\":\"",
                           trigger->trigger_en, trigger->trigger_mode, trigger->trigger_pos,
                           trigger->trigger_stages);
    for (int j = 0; j < TriggerProbes; j++)
        g_string_append_c(s, (char)trigger->trigger0[TriggerStages][j]);
    g_string_append(s, "\",\"list\":[");
    for (int i = 0; i < TriggerStages; i++) {
        g_string_append_printf(s, "%s{\"v0\":\"", i ? "," : "");
        for (int j = 0; j < TriggerProbes; j++)
            g_string_append_c(s, (char)trigger->trigger0[i][j]);
        g_string_append(s, "\",\"v1\":\"");
        for (int j = 0; j < TriggerProbes; j++)
            g_string_append_c(s, (char)trigger->trigger1[i][j]);
        g_string_append_printf(s, "\",\"logic\":%d,\"inv0\":%d,\"inv1\":%d,\"count0\":%u,\"count1\":%u}",
                               trigger->trigger_logic[i], trigger->trigger0_inv[i], trigger->trigger1_inv[i],
                               trigger->trigger0_count[i], trigger->trigger1_count[i]);
    }
    g_string_append(s, "]}");
    return copy_out(s, buf, buflen);
}

DSLC_API const char *dslc_version(void) { return "dslcap 1.1 / libsigrok4DSL"; }
