#include <algorithm>
#include <cerrno>
#include <cstddef>
#include <cstdio>
#include <filesystem>
#include <string>
#include <utility>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <share.h>
#include <sys/locking.h>
#include <sys/stat.h>
#define EXPORT extern "C" __declspec(dllexport)
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#define EXPORT extern "C" __attribute__((visibility("default")))
#endif
#define STRINGIFY_(x) #x
#define STRINGIFY(x) STRINGIFY_(x)

namespace {
using Path = std::filesystem::path;
using Char = Path::value_type;
class Descriptor {
public:
    int fd;
    explicit Descriptor(const Path& path, bool lock) {
#ifdef _WIN32
        fd = -1;
        const auto error = _wsopen_s(&fd, path.c_str(), (lock ? _O_RDWR : _O_WRONLY) |
            _O_BINARY | _O_CREAT | _O_NOINHERIT, _SH_DENYNO, _S_IREAD | _S_IWRITE);
        if (error) errno = error;
#else
        do { fd = ::open(path.c_str(), (lock ? O_RDWR : O_WRONLY) | O_CREAT | O_CLOEXEC, 0600); }
        while (fd < 0 && errno == EINTR);
#endif
    }
    Descriptor(const Descriptor&) = delete;
    Descriptor& operator=(const Descriptor&) = delete;
    int close() noexcept {
        if (fd < 0) return 0;
        const auto owned = std::exchange(fd, -1);
#ifdef _WIN32
        return _close(owned);
#else
        return ::close(owned);
#endif
    }
    ~Descriptor() { close(); }
};

int acquire(int fd) {
#ifdef _WIN32
    const auto size = _filelengthi64(fd);
    if (size < 0 || (size == 0 && _write(fd, "\0", 1) != 1) || _lseeki64(fd, 0, SEEK_SET) < 0) return -1;
    return _locking(fd, _LK_LOCK, 1);
#else
    int result;
    do { result = flock(fd, LOCK_EX); } while (result < 0 && errno == EINTR);
    return result;
#endif
}

int release(int fd) {
#ifdef _WIN32
    return _lseeki64(fd, 0, SEEK_SET) < 0 ? -1 : _locking(fd, _LK_UNLCK, 1);
#else
    return flock(fd, LOCK_UN);
#endif
}

int write_bytes(int fd, const char* bytes, std::size_t size) {
    while (size) {
        const auto count = static_cast<unsigned>(std::min<std::size_t>(size, 1u << 20));
#ifdef _WIN32
        const auto written = _write(fd, bytes, count);
#else
        const auto written = write(fd, bytes, count);
#endif
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) return written == 0 ? EIO : errno;
        bytes += written;
        size -= static_cast<std::size_t>(written);
    }
    return 0;
}

template<class Write>
int append(const Char* filename, Write write_record) {
    if (!filename || !*filename) return EINVAL;
    const Path path(filename);
    auto name = Path(".").native() + path.filename().native() + Path(".lock").native();
    Descriptor lock(path.parent_path() / name, true);
    if (lock.fd < 0 || acquire(lock.fd) < 0) return errno;
    int error = 0;
    {
        Descriptor output(path, false);
        if (output.fd < 0) error = errno;
        else {
#ifdef _WIN32
            const auto end = _lseeki64(output.fd, 0, SEEK_END);
#else
            const auto end = lseek(output.fd, 0, SEEK_END);
#endif
            error = end < 0 ? errno : write_record(output.fd);
            if (output.close() < 0 && !error) error = errno;
        }
    }
    if (release(lock.fd) < 0 && !error) error = errno;
    return error;
}
}

EXPORT const char* sirui_jsonl_source() noexcept { return STRINGIFY(JSONL_SOURCE_HASH); }

EXPORT int sirui_jsonl_append(const Char* path, const char* bytes, std::size_t length) noexcept {
    if (!bytes && length) return EINVAL;
    try { return append(path, [&](int fd) { return write_bytes(fd, bytes, length); }); }
    catch (const std::bad_alloc&) { return ENOMEM; }
    catch (...) { return EINVAL; }
}

#ifdef JSONL_CLI
#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    if (_setmode(_fileno(stdin), _O_BINARY) < 0) return 1;
#else
int main(int argc, char** argv) {
#endif
    if (argc != 2) { std::fputs("usage: append_jsonl FILE < encoded-records\n", stderr); return 2; }
    try {
        std::string record;
        char block[64 * 1024];
        while (const auto count = std::fread(block, 1, sizeof(block), stdin)) record.append(block, count);
        if (std::ferror(stdin)) { std::perror("stdin"); return 1; }
        const auto error = sirui_jsonl_append(argv[1], record.data(), record.size());
        if (error) { errno = error; std::perror("append_jsonl"); return 1; }
    } catch (const std::exception& e) { std::fprintf(stderr, "%s\n", e.what()); return 1; }
    return 0;
}
#endif
