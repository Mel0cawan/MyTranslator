#pragma once
#include <windows.h>
#include <GL/gl.h>
#include <algorithm>
#pragma comment(lib, "opengl32.lib")

// ReShade 6.8 cannot read some default OpenGL framebuffers via capture_screenshot.
// Read only the requested rows in the current context and restore the game's pack state.
inline bool read_gl(unsigned char *pixels, unsigned width, unsigned height) {
    if (!wglGetCurrentContext()) return false;
    using bind_fn = void (APIENTRY *)(GLenum, GLuint);
    auto bind_frame = reinterpret_cast<bind_fn>(wglGetProcAddress("glBindFramebuffer"));
    auto bind_buffer = reinterpret_cast<bind_fn>(wglGetProcAddress("glBindBuffer"));
    if (!bind_frame || !bind_buffer) return false;
    constexpr GLenum read_frame = 0x8CA8, pack_buffer = 0x88EB;
    GLint frame, buffer, source, row, lines, skip, alignment;
    glGetIntegerv(0x8CAA, &frame); // GL_READ_FRAMEBUFFER_BINDING
    glGetIntegerv(0x88ED, &buffer); // GL_PIXEL_PACK_BUFFER_BINDING
    bind_frame(read_frame, 0);
    bind_buffer(pack_buffer, 0);
    glGetIntegerv(GL_READ_BUFFER, &source);
    glGetIntegerv(GL_PACK_ROW_LENGTH, &row);
    glGetIntegerv(GL_PACK_SKIP_ROWS, &lines);
    glGetIntegerv(GL_PACK_SKIP_PIXELS, &skip);
    glGetIntegerv(GL_PACK_ALIGNMENT, &alignment);
    glReadBuffer(GL_BACK);
    glPixelStorei(GL_PACK_ROW_LENGTH, 0);
    glPixelStorei(GL_PACK_SKIP_ROWS, 0);
    glPixelStorei(GL_PACK_SKIP_PIXELS, 0);
    glPixelStorei(GL_PACK_ALIGNMENT, 4);
    glReadPixels(0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE, pixels);
    glPixelStorei(GL_PACK_ALIGNMENT, alignment);
    glPixelStorei(GL_PACK_SKIP_PIXELS, skip);
    glPixelStorei(GL_PACK_SKIP_ROWS, lines);
    glPixelStorei(GL_PACK_ROW_LENGTH, row);
    glReadBuffer(source);
    bind_buffer(pack_buffer, buffer);
    bind_frame(read_frame, frame);
    const unsigned pitch = width * 4;
    for (unsigned y = 0; y < height / 2; ++y)
        std::swap_ranges(pixels + y * pitch, pixels + (y + 1) * pitch, pixels + (height - 1 - y) * pitch);
    return true;
}
