// ReShade 6.8 add-on. The translator owns the session and requests individual frames.
#include <imgui.h>
#include <reshade.hpp>
#include <cstdint>
#include <cstdio>
#include <vector>
#include "ReadGL.hpp"

using namespace reshade;
using namespace reshade::api;
constexpr unsigned capacity = 3840 * 2160 * 4;
struct Header {
    volatile LONG heartbeat, request, ready, width, height, update, applied, left, top, w, h, bottom;
    LONG bgr, generation, reserved[2];
};
static_assert(sizeof(Header) == 64);

struct __declspec(uuid("77304aba-cd31-486d-97d5-d36886bcb695")) Channel {
    HANDLE available = nullptr;
    Header *header = nullptr;
    ULONGLONG next_check = 0, retry_capture = 0;
    LONG generation = 0;
    resource texture = {};
    resource_view view = {};
    command_queue *explicit_queue = nullptr;
    unsigned tw = 0, th = 0, x = 0, y = 0;
    char name[96] = {};
    std::vector<unsigned char> scratch;

    void clear(device *dev) {
        // On explicit APIs a submitted frame can still reference the old view.
        if (texture.handle && explicit_queue) explicit_queue->wait_idle();
        if (view.handle) dev->destroy_resource_view(view);
        if (texture.handle) dev->destroy_resource(texture);
        view = {}; texture = {};
    }
    void disconnect(device *dev) {
        clear(dev);
        if (header) UnmapViewOfFile(header);
        header = nullptr;
        std::vector<unsigned char>().swap(scratch);
    }
};

static void init(effect_runtime *rt) {
    auto *ch = rt->create_private_data<Channel>();
    const auto api = rt->get_device()->get_api();
    if (api == device_api::d3d12 || api == device_api::vulkan)
        ch->explicit_queue = rt->get_command_queue();
    else if (api != device_api::d3d9 && api != device_api::d3d11 && api != device_api::opengl)
        return;
    char event[108];
    sprintf_s(ch->name, "Local\\MyTranslator.1.%lu.%llu", GetCurrentProcessId(),
              static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(rt->get_hwnd())));
    sprintf_s(event, "%s.ready", ch->name);
    ch->available = CreateEventA(nullptr, TRUE, TRUE, event);
}

static void destroy(effect_runtime *rt) {
    auto *ch = rt->get_private_data<Channel>();
    if (!ch) return;
    ch->disconnect(rt->get_device());
    if (ch->available) CloseHandle(ch->available);
    rt->destroy_private_data<Channel>();
}

static void draw(effect_runtime *rt) {
    auto *ch = rt->get_private_data<Channel>();
    if (!ch || !ch->available) return;
    auto *dev = rt->get_device();
    const auto now = GetTickCount64();
    if (!ch->header) {
        if (now < ch->next_check) return;
        ch->next_check = now + 400;
        HANDLE file = OpenFileMappingA(FILE_MAP_WRITE, FALSE, ch->name);
        if (!file) return;
        ch->header = static_cast<Header *>(MapViewOfFile(file, FILE_MAP_WRITE, 0, 0, sizeof(Header) + 2 * capacity));
        CloseHandle(file);
        if (!ch->header) return;
    }
    Header &s = *ch->header;
    if (s.generation != ch->generation) {
        ch->clear(dev);
        ch->generation = s.generation;
    }
    const DWORD tick = s.heartbeat;
    if (!tick || LONG(DWORD(now) - tick) > 1500 || GetForegroundWindow() != rt->get_hwnd()) {
        ch->disconnect(dev);
        return;
    }
    unsigned width, height;
    rt->get_screenshot_width_and_height(&width, &height);
    if (!width || !height || width > 4096 || height > 4096 || width * height > capacity / 4) return;
    auto *pixels = reinterpret_cast<unsigned char *>(&s + 1);
    const LONG request = s.request;
    if (request != s.ready) {
        // A failed GPU readback must not be retried on every rendered frame.
        if (now < ch->retry_capture) return;
        ch->retry_capture = now + 250;
        const auto fmt = format_to_default_typed(dev->get_resource_desc(rt->get_current_back_buffer()).texture.format, 0);
        if (fmt != format::r8g8b8a8_unorm && fmt != format::b8g8r8a8_unorm &&
            fmt != format::b8g8r8x8_unorm && fmt != format::r8g8b8x8_unorm &&
            fmt != format::r8g8b8a8_unorm_srgb && fmt != format::b8g8r8a8_unorm_srgb) return;
        const unsigned row = s.bottom ? height * 3 / 5 : 0;
        try { ch->scratch.resize(width * height * 4); } catch (...) { return; }
        const bool gl = dev->get_api() == device_api::opengl;
        const bool captured = gl ? read_gl(ch->scratch.data(), width, height - row)
                                 : rt->capture_screenshot(ch->scratch.data());
        if (!captured || s.generation != ch->generation) return;
        ch->retry_capture = 0;
        memcpy(pixels, ch->scratch.data() + (gl ? 0 : row * width * 4), (height - row) * width * 4);
        s.width = width; s.height = height - row;
        s.bgr = !gl && (fmt == format::b8g8r8a8_unorm || fmt == format::b8g8r8x8_unorm);
        InterlockedExchange(&s.ready, request);
    }
    const LONG update = s.update;
    if (update != s.applied) {
        const unsigned w = s.w, h = s.h, x = s.left, y = s.top + (s.bottom ? height * 3 / 5 : 0);
        // ReShade 6.8 does not expose command-list texture uploads on D3D12/Vulkan.
        if (ch->explicit_queue || ch->tw != w || ch->th != h) ch->clear(dev);
        if (w && h && w <= width && h <= height && x <= width - w && y <= height - h) {
            const format fmt = format::r8g8b8a8_unorm;
            const subresource_data data{pixels + capacity, w * 4, w * h * 4};
            if (!ch->texture.handle) {
                const resource_desc desc(w, h, 1, 1, fmt, 1, memory_heap::default_, resource_usage::shader_resource);
                if (!dev->create_resource(desc, &data, resource_usage::shader_resource, &ch->texture) ||
                    !dev->create_resource_view(ch->texture, resource_usage::shader_resource, resource_view_desc(fmt), &ch->view)) {
                    ch->clear(dev);
                    return;
                }
            } else dev->update_texture_region(data, ch->texture, 0);
            ch->tw = w; ch->th = h; ch->x = x; ch->y = y;
        } else ch->clear(dev);
        InterlockedExchange(&s.applied, update);
    }
    if (ch->view.handle)
        ImGui::GetBackgroundDrawList()->AddImage(ImTextureRef(ch->view.handle),
            ImVec2(float(ch->x), float(ch->y)), ImVec2(float(ch->x + ch->tw), float(ch->y + ch->th)));
}

extern "C" __declspec(dllexport) const char *NAME = "MyTranslator";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "Local translations for the foreground game";
BOOL WINAPI DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        if (!register_addon(module)) return FALSE;
        register_event<addon_event::init_effect_runtime>(init);
        register_event<addon_event::destroy_effect_runtime>(destroy);
        register_event<addon_event::reshade_overlay>(draw);
    } else if (reason == DLL_PROCESS_DETACH) unregister_addon(module);
    return TRUE;
}
