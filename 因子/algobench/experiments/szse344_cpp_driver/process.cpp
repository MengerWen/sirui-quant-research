#include "driver.hpp"

#include <bit>
#include <cerrno>
#include <system_error>
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#else
#include <csignal>
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif

namespace b2 {
namespace {
static_assert(std::endian::native == std::endian::little);

#ifdef _WIN32
using Handle = HANDLE;
constexpr Handle invalid = nullptr;
void close_handle(Handle value) { CloseHandle(value); }
[[noreturn]] void system_error(const char* reason) {
    throw std::system_error(static_cast<int>(GetLastError()), std::system_category(), reason);
}
#else
using Handle = int;
constexpr Handle invalid = -1;
void close_handle(Handle value) { close(value); }
[[noreturn]] void system_error(const char* reason) {
    throw std::system_error(errno, std::generic_category(), reason);
}
void spawn_check(int code) {
    if (code) throw std::system_error(code, std::generic_category(), "spawn opening-stock-stream");
}
#endif

struct OwnedHandle {
    explicit OwnedHandle(Handle value = invalid) : value(value) {}
    ~OwnedHandle() { reset(); }
    OwnedHandle(const OwnedHandle&) = delete;
    OwnedHandle& operator=(const OwnedHandle&) = delete;
    void reset(Handle next = invalid) {
        if (value != invalid) close_handle(value);
        value = next;
    }
    Handle value;
};

void make_pipe(OwnedHandle& read_end, OwnedHandle& write_end) {
    Handle handles[2];
#ifdef _WIN32
    SECURITY_ATTRIBUTES security{sizeof(security), nullptr, TRUE};
    if (!CreatePipe(&handles[0], &handles[1], &security, 0)) system_error("create probe pipe");
#else
    if (pipe2(handles, O_CLOEXEC)) system_error("create probe pipe");
#endif
    read_end.reset(handles[0]);
    write_end.reset(handles[1]);
}

void write_all(Handle handle, const void* source, std::size_t size) {
    auto cursor = static_cast<const char*>(source);
    while (size) {
#ifdef _WIN32
        DWORD n = 0;
        if (!WriteFile(handle, cursor, static_cast<DWORD>(std::min<std::size_t>(size, 256 * mib)), &n, nullptr))
            system_error("write stock request");
#else
        const auto n = write(handle, cursor, size);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) system_error("write stock request");
#endif
        if (!n) throw std::runtime_error("stock request write made no progress");
        cursor += n;
        size -= n;
    }
}

bool read_all(Handle handle, void* destination, std::size_t size) {
    auto cursor = static_cast<char*>(destination);
    const auto original = size;
    while (size) {
#ifdef _WIN32
        DWORD n = 0;
        if (!ReadFile(handle, cursor, static_cast<DWORD>(size), &n, nullptr) &&
                GetLastError() != ERROR_BROKEN_PIPE) system_error("read stock response");
#else
        const auto n = read(handle, cursor, size);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) system_error("read stock response");
#endif
        if (!n) {
            if (size == original) return false;
            throw std::runtime_error("truncated stock response");
        }
        cursor += n;
        size -= n;
    }
    return true;
}
}  // namespace

struct Probe::Process {
    OwnedHandle input, output;
#ifdef _WIN32
    OwnedHandle child;
#else
    pid_t child = -1;
#endif
    std::optional<int> exit;
};

Probe::Probe(const fs::path& executable, const std::vector<std::string>& args)
    : process_(std::make_unique<Process>()) {
    OwnedHandle child_in, child_out;
    make_pipe(child_in, process_->input);
    make_pipe(process_->output, child_out);
#ifdef _WIN32
    const auto no_inherit = [](Handle handle) {
        if (!SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0)) system_error("protect probe pipe");
    };
    no_inherit(process_->input.value);
    no_inherit(process_->output.value);
    OwnedHandle stderr_copy;
    const auto stderr_handle = GetStdHandle(STD_ERROR_HANDLE);
    if (!DuplicateHandle(GetCurrentProcess(), stderr_handle, GetCurrentProcess(), &stderr_copy.value,
                         0, TRUE, DUPLICATE_SAME_ACCESS)) system_error("duplicate probe stderr");

    STARTUPINFOEXW startup{};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = child_in.value;
    startup.StartupInfo.hStdOutput = child_out.value;
    startup.StartupInfo.hStdError = stderr_copy.value;
    Handle inherited[] = {child_in.value, child_out.value, stderr_copy.value};
    SIZE_T bytes = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &bytes);
    std::vector<unsigned char> attributes(bytes);
    startup.lpAttributeList = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(attributes.data());
    if (!InitializeProcThreadAttributeList(startup.lpAttributeList, 1, 0, &bytes))
        system_error("initialize probe handle list");
    struct Attributes {
        LPPROC_THREAD_ATTRIBUTE_LIST value;
        ~Attributes() { DeleteProcThreadAttributeList(value); }
    } cleanup{startup.lpAttributeList};
    if (!UpdateProcThreadAttribute(startup.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                   inherited, sizeof(inherited), nullptr, nullptr))
        system_error("set probe handle list");
    // Every argument after argv[0] is a validated ASCII mode or integer.
    auto command = L"\"" + executable.wstring() + L"\"";
    for (const auto& arg : args) command += L" " + utf8_path(arg).wstring();
    PROCESS_INFORMATION info{};
    if (!CreateProcessW(executable.c_str(), command.data(), nullptr, nullptr, TRUE,
                        EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW, nullptr, nullptr,
                        &startup.StartupInfo, &info)) system_error("start opening-stock-stream");
    process_->child.reset(info.hProcess);
    CloseHandle(info.hThread);
#else
    posix_spawn_file_actions_t actions;
    spawn_check(posix_spawn_file_actions_init(&actions));
    struct Actions {
        posix_spawn_file_actions_t& value;
        ~Actions() { posix_spawn_file_actions_destroy(&value); }
    } cleanup{actions};
    spawn_check(posix_spawn_file_actions_adddup2(&actions, child_in.value, STDIN_FILENO));
    spawn_check(posix_spawn_file_actions_adddup2(&actions, child_out.value, STDOUT_FILENO));
    std::vector<std::string> command{path_text(executable)};
    command.insert(command.end(), args.begin(), args.end());
    std::vector<char*> argv;
    for (auto& arg : command) argv.push_back(arg.data());
    argv.push_back(nullptr);
    spawn_check(posix_spawn(&process_->child, executable.c_str(), &actions, nullptr, argv.data(), environ));
#endif
}

Probe::~Probe() {
    if (!process_->exit) {
        stop();
        close_input();
        try { wait(); } catch (const std::exception&) {}
    }
}

void Probe::send(const Header& header, const std::string& options, const ds::Envelope& envelope) {
    write_all(process_->input.value, header.data(), sizeof(header));
    write_all(process_->input.value, options.data(), options.size());
    for (const auto& segment : envelope.segments)
        write_all(process_->input.value, segment->data(), segment->size());
}

bool Probe::receive(Header& header, std::string& bytes) {
    if (!read_all(process_->output.value, header.data(), sizeof(header))) return false;
    require(header[2] > 0 && header[2] <= max_reply && header[1] <= 1, "invalid stock response header");
    bytes.resize(static_cast<std::size_t>(header[2]));
    require(read_all(process_->output.value, bytes.data(), bytes.size()), "missing stock response payload");
    return true;
}

void Probe::close_input() { process_->input.reset(); }

void Probe::stop() noexcept {
#ifdef _WIN32
    TerminateProcess(process_->child.value, 1);
#else
    kill(process_->child, SIGKILL);
#endif
}

int Probe::wait() {
    if (process_->exit) return *process_->exit;
#ifdef _WIN32
    if (WaitForSingleObject(process_->child.value, INFINITE) != WAIT_OBJECT_0) system_error("wait for probe");
    DWORD status = 0;
    if (!GetExitCodeProcess(process_->child.value, &status)) system_error("read probe status");
    process_->exit = static_cast<int>(status);
#else
    int status = 0;
    while (waitpid(process_->child, &status, 0) < 0) {
        if (errno != EINTR) system_error("wait for probe");
    }
    process_->exit = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
#endif
    return *process_->exit;
}
}  // namespace b2
