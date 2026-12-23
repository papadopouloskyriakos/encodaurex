#include "bench.hpp"
#include <fcntl.h>
#include <fstream>
#include <openssl/sha.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace ea {
static_assert(std::endian::native == std::endian::little);
static unsigned le(const uint8_t *ptr, int size) {
  unsigned result = 0;
  for (int idx = 0; idx < size; idx++)
    result |= unsigned(ptr[idx]) << (8 * idx);
  return result;
}
Output::Output(const Path &path) : destination(path) {
  require(!path.empty() && !std::filesystem::exists(path),
          "output already exists or has no name");
  auto pattern = (path.parent_path() / ".encodaurex-XXXXXX").string();
  int fd = mkstemp(pattern.data());
  require(fd >= 0, "cannot create temporary output");
  tmp = pattern;
  handle = fdopen(fd, "w+b");
  if (!handle) {
    close(fd);
    unlink(tmp.c_str());
    throw Error("cannot open temporary output");
  }
}
Output::~Output() {
  if (handle)
    fclose(handle);
  if (!tmp.empty())
    unlink(tmp.c_str());
}
void Output::write(const void *data, size_t count) {
  require(!count || fwrite(data, 1, count, handle) == count,
          "output write failed");
}
void Output::rewind() {
  require(!fseek(handle, 0, SEEK_SET), "output seek failed");
}
void Output::commit() {
  require(!fflush(handle) && !fsync(fileno(handle)), "cannot flush output");
  require(!link(tmp.c_str(), destination.c_str()),
          "cannot publish output without overwrite");
}
Writer::Writer(Output &target) : out(target) {
  std::array<uint8_t, 44> header{};
  out.write(header.data(), header.size());
}
void Writer::pcm(const int16_t *stereo, size_t count) {
  require(frames + count <= (UINT32_MAX - 36) / 4, "WAV exceeds RIFF limit");
  out.write(stereo, count * 4);
  frames += count;
}
void Writer::silence(size_t count) {
  std::array<int16_t, 2048> zero{};
  while (count) {
    auto chunk = std::min(count, zero.size() / 2);
    pcm(zero.data(), chunk);
    count -= chunk;
  }
}
void Writer::finish() {
  uint32_t size = frames * 4, chunk = size + 36;
  uint8_t header[44] = {
      'R', 'I', 'F', 'F', 0,  0, 0,   0,   'W', 'A',  'V',  'E', 'f', 'm', 't',
      ' ', 16,  0,   0,   0,  1, 0,   2,   0,   0x80, 0xbb, 0,   0,   0,   0xee,
      2,   0,   4,   0,   16, 0, 'd', 'a', 't', 'a',  0,    0,   0,   0};
  memcpy(header + 4, &chunk, 4);
  memcpy(header + 40, &size, 4);
  out.rewind();
  out.write(header, 44);
  out.commit();
}
Wave::Wave(const Path &path) {
  int fd = open(path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
  require(fd >= 0, "cannot open WAV");
  struct stat info {};
  bool valid = !fstat(fd, &info) && S_ISREG(info.st_mode) &&
               info.st_size >= 44 &&
               uint64_t(info.st_size) <= uint64_t(UINT32_MAX) + 8;
  if (!valid) {
    close(fd);
    throw Error("invalid WAV file size or type");
  }
  length = info.st_size;
  auto area = mmap(nullptr, length, PROT_READ, MAP_PRIVATE, fd, 0);
  close(fd);
  require(area != MAP_FAILED, "cannot map WAV");
  mapped = static_cast<const uint8_t *>(area);
  try {
    require(!memcmp(mapped, "RIFF", 4) && !memcmp(mapped + 8, "WAVE", 4) &&
                uint64_t(le(mapped + 4, 4)) + 8 == length,
            "invalid RIFF length or WAV type");
    size_t start = 0, size = 0, offset = 12;
    while (offset + 8 <= length) {
      auto ptr = mapped + offset;
      size_t count = le(ptr + 4, 4);
      offset += 8;
      require(count <= length - offset, "truncated WAV chunk");
      if (!memcmp(ptr, "fmt ", 4)) {
        auto fmt = ptr + 8;
        require(!bits && count >= 16 && le(fmt, 2) == 1 &&
                    le(fmt + 2, 2) == 2 && le(fmt + 4, 4) == rate,
                "expected stereo PCM at 48 kHz");
        bits = le(fmt + 14, 2);
        require((bits == 16 || bits == 32) &&
                    le(fmt + 12, 2) == unsigned(bits / 4) &&
                    le(fmt + 8, 4) == unsigned(rate * bits / 4),
                "invalid PCM format");
      }
      if (!memcmp(ptr, "data", 4)) {
        require(bits && !start, "invalid WAV data order");
        start = offset;
        size = count;
      }
      offset += count + (count % 2);
    }
    require(offset == length && bits && start && size % (bits / 4) == 0,
            "incomplete WAV");
    signal.frames = size / (bits / 4);
    samples = {mapped + start, size};
    signal.sample = [ptr = mapped + start, width = bits / 8](size_t frame) {
      Pair result;
      for (int side = 0; side < 2; side++) {
        auto sample = ptr + (2 * frame + side) * width;
        if (width == 2) {
          int16_t value;
          memcpy(&value, sample, 2);
          result[side] = value;
        } else {
          int32_t value;
          memcpy(&value, sample, 4);
          result[side] = value / 65536.;
        }
      }
      return result;
    };
  } catch (...) {
    munmap(area, length);
    throw;
  }
}
Wave::~Wave() {
  if (mapped)
    munmap(const_cast<uint8_t *>(mapped), length);
}
Pair Signal::at(double pos) const {
  require(pos >= 0 && pos < double(frames), "truncated PCM");
  size_t idx = pos;
  auto first = sample(idx), next = sample(std::min(idx + 1, frames - 1));
  for (int side = 0; side < 2; side++)
    first[side] += (next[side] - first[side]) * (pos - idx);
  return first;
}
Bytes load(const Path &path, size_t bound) {
  require(std::filesystem::is_regular_file(path),
          "expected regular input file");
  auto size = std::filesystem::file_size(path);
  require(size <= bound, "input exceeds limit");
  std::ifstream file(path, std::ios::binary);
  Bytes bytes(size);
  require(bool(file.read(reinterpret_cast<char *>(bytes.data()), size)) &&
              file.peek() == EOF,
          "input read failed");
  return bytes;
}
Bytes digest(const Bytes &data) {
  Bytes result(SHA256_DIGEST_LENGTH);
  SHA256(data.data(), data.size(), result.data());
  return result;
}
} // namespace ea
