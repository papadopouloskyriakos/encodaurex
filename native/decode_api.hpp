#pragma once
#include <cstddef>
#include <cstdint>
extern "C" {
const char *ea_decode_error();
int ea_decode_create(void **handle, const char *runtime, const char *split,
                     const char *fallback);
int ea_decode_activate(void *handle, const char *library,
                       const char *candidate);
int ea_decode_segment(void *handle, const uint8_t *packed, size_t bytes,
                      int books, size_t tokens, float scale, float *output,
                      size_t capacity, unsigned *profile);
int ea_decode_destroy(void *handle);
}
