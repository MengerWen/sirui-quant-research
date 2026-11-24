#include "linux_process.hpp"
#include "resources.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <iostream>
#include <poll.h>
#include <spawn.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <system_error>
#include <thread>
#include <unistd.h>

extern char** environ;

namespace guard {
namespace {
volatile std::sig_atomic_t received_signal = 0;
constexpr std::array handled_signals{SIGINT, SIGTERM, SIGHUP, SIGPIPE};
std::array<struct sigaction, handled_signals.size()> previous{};

void on_signal(int number) { received_signal = number; }

void checked(int error, const std::string& context) {
    if (error) throw std::system_error(error, std::generic_category(), context);
}

void close_fd(int& fd) {
    if (fd >= 0) ::close(std::exchange(fd, -1));
}

struct Pipe {
    int fds[2]{-1, -1};
    explicit Pipe(bool enabled) {
        if (!enabled) return;
        if (pipe2(fds, O_CLOEXEC) < 0) checked(errno, "create output pipe");
        if (fcntl(fds[0], F_SETFL, O_NONBLOCK) < 0) {
            const auto error = errno;
            close_fd(fds[0]);
            close_fd(fds[1]);
            checked(error, "configure output pipe");
        }
        // Busy producers should not block between two guard checks if the kernel allows growth.
        fcntl(fds[0], F_SETPIPE_SZ, 256 * 1024);
    }
    ~Pipe() { close_fd(fds[0]); close_fd(fds[1]); }
};

struct SpawnOptions {
    posix_spawn_file_actions_t actions;
    posix_spawnattr_t attrs;
    SpawnOptions() {
        checked(posix_spawn_file_actions_init(&actions), "create spawn file actions");
        const auto error = posix_spawnattr_init(&attrs);
        if (error) posix_spawn_file_actions_destroy(&actions);
        checked(error, "create spawn attributes");
    }
    ~SpawnOptions() {
        posix_spawn_file_actions_destroy(&actions);
        posix_spawnattr_destroy(&attrs);
    }
};

void send_bytes(int fd, const char* data, std::size_t count, bool required) {
    while (count) {
        const auto written = ::write(fd, data, count);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) {
            if (required) checked(written < 0 ? errno : EIO, "write guard output");
            return;
        }
        data += written;
        count -= static_cast<std::size_t>(written);
    }
}

void mirror_bytes(int stream, const char* data, std::size_t count) {
    struct stat info {};
    if (fstat(stream, &info) != 0) return;
    if (S_ISREG(info.st_mode)) {
        send_bytes(stream, data, count, false);
        return;
    }
    // Use a separate open description so a slow reader cannot stop the guard
    // loop and the caller's inherited descriptor stays in its original mode.
    const auto path = "/proc/self/fd/" + std::to_string(stream);
    int mirror = ::open(path.c_str(), O_WRONLY | O_NONBLOCK | O_CLOEXEC | O_NOCTTY);
    if (mirror < 0) return;
    send_bytes(mirror, data, count, false);
    close_fd(mirror);
}
}  // namespace

SignalHandlers::SignalHandlers() {
    received_signal = 0;
    for (std::size_t i = 0; i < handled_signals.size(); ++i) {
        struct sigaction handler {};
        sigemptyset(&handler.sa_mask);
        handler.sa_handler = handled_signals[i] == SIGPIPE ? SIG_IGN : on_signal;
        if (sigaction(handled_signals[i], &handler, &previous[i]) < 0) {
            const auto error = errno;
            for (std::size_t j = 0; j < i; ++j) sigaction(handled_signals[j], &previous[j], nullptr);
            checked(error, "install guard signal handler");
        }
    }
}

SignalHandlers::~SignalHandlers() {
    for (std::size_t i = 0; i < handled_signals.size(); ++i)
        sigaction(handled_signals[i], &previous[i], nullptr);
}

void check_signal() {
    if (received_signal) throw Signal(received_signal);
}

void sleep_for(double seconds) {
    if (seconds > 0) std::this_thread::sleep_for(ch::duration<double>(seconds));
}

Process::Process(const Args& args, bool group, const fs::path& log, bool capture,
                 const Environment& overrides) : capture_(capture) {
    const bool pipe = capture || !log.empty();
    Pipe output(pipe), error(pipe);
    SpawnOptions spawn;
    if (pipe) {
        checked(posix_spawn_file_actions_adddup2(&spawn.actions, output.fds[1], STDOUT_FILENO), "redirect stdout");
        checked(posix_spawn_file_actions_adddup2(&spawn.actions, error.fds[1], STDERR_FILENO), "redirect stderr");
    }
    if (capture) checked(posix_spawn_file_actions_addopen(&spawn.actions, STDIN_FILENO,
                           "/dev/null", O_RDONLY, 0), "redirect stdin");
    sigset_t defaults;
    sigemptyset(&defaults);
    for (const auto signum : handled_signals) sigaddset(&defaults, signum);
    checked(posix_spawnattr_setsigdefault(&spawn.attrs, &defaults), "set child signal defaults");
    checked(posix_spawnattr_setflags(&spawn.attrs, POSIX_SPAWN_SETSIGDEF | (group ? POSIX_SPAWN_SETPGROUP : 0)),
            "set child process-group flags");
    if (group) checked(posix_spawnattr_setpgroup(&spawn.attrs, 0), "set child process group");
    std::vector<char*> argv;
    for (const auto& arg : args) argv.push_back(const_cast<char*>(arg.c_str()));
    argv.push_back(nullptr);
    std::vector<std::string> env_text;
    std::vector<char*> env;
    if (!overrides.empty()) {
        for (auto p = environ; *p; ++p) {
            const std::string_view value(*p);
            if (!overrides.contains(std::string(value.substr(0, value.find('='))))) env_text.emplace_back(value);
        }
        for (const auto& [key, value] : overrides) env_text.push_back(key + "=" + value);
        for (auto& arg : env_text) env.push_back(arg.data());
        env.push_back(nullptr);
    }
    if (!log.empty()) {
        if (log.has_parent_path()) fs::create_directories(log.parent_path());
        log_ = ::open(log.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
        if (log_ < 0) checked(errno, "open guard log");
    }
    pid_t child = 0;
    const auto status = posix_spawnp(&child, argv.front(), &spawn.actions, &spawn.attrs,
                                     argv.data(), env.empty() ? environ : env.data());
    if (status) close_fd(log_);
    checked(status, "start " + args.front());
    pid_ = child;
    output_ = std::exchange(output.fds[0], -1);
    error_ = std::exchange(error.fds[0], -1);
}

Process::~Process() {
    close_fd(output_);
    close_fd(error_);
    close_fd(log_);
    if (!status_ && pid_ > 0) {
        int status;
        waitpid(pid_, &status, WNOHANG);
    }
}

bool Process::pump() {
    bool received = false;
    auto drain = [&](int& fd, int sink, std::string& text) {
        if (fd < 0) return;
        std::array<char, 64 * 1024> data;
        // A chatty child must yield to cgroup and watchdog checks.
        for (int chunk = 0; chunk < 8; ++chunk) {
            const auto count = ::read(fd, data.data(), data.size());
            if (count < 0 && errno == EINTR) continue;
            if (count <= 0) {
                if (count == 0 || errno != EAGAIN) close_fd(fd);
                break;
            }
            received = true;
            if (capture_) {
                const auto limit = 128 * 1024;
                if (text.size() < limit)
                    text.append(data.data(), std::min<std::size_t>(limit - text.size(), count));
            } else {
                send_bytes(log_, data.data(), count, true);
                mirror_bytes(sink, data.data(), count);
            }
        }
    };
    drain(output_, STDOUT_FILENO, stdout_text);
    drain(error_, STDERR_FILENO, stderr_text);
    return received;
}

void Process::await_output(double timeout) const {
    struct pollfd streams[]{{output_, POLLIN, 0}, {error_, POLLIN, 0}};
    ::poll(streams, 2, static_cast<int>(std::max(1.0, timeout * 1000)));
}

std::optional<int> Process::poll() {
    if (status_) return status_;
    int status;
    const auto result = waitpid(pid_, &status, WNOHANG);
    if (result < 0 && errno != EINTR) checked(errno, "wait for child");
    if (result > 0) status_ = WIFSIGNALED(status) ? 128 + WTERMSIG(status) : WEXITSTATUS(status);
    return status_;
}

std::optional<int> Process::wait(double timeout, bool interruptible) {
    const auto deadline = steady_seconds() + timeout;
    do {
        if (interruptible) check_signal();
        pump();
        if (const auto status = poll()) {
            pump();
            return status;
        }
        if (steady_seconds() >= deadline) break;
        await_output(std::min(0.05, timeout));
    } while (true);
    return std::nullopt;
}

void Process::signal(int signum, bool group) const {
    if (!group && status_) return;
    if (kill(group ? -pid_ : pid_, signum) < 0 && errno != ESRCH)
        checked(errno, "signal child");
}

int control(const Args& args, std::string* output, std::string* error, double timeout) {
    Process child(args, true, {}, true);
    const auto status = child.wait(timeout, false);
    if (!status) {
        child.signal(SIGKILL, true);
        child.wait(1, false);
        throw std::runtime_error("timed out running " + args.front());
    }
    if (output) *output = std::move(child.stdout_text);
    if (error) *error = std::move(child.stderr_text);
    return *status;
}

void quiet_control(const Args& args, double timeout) noexcept {
    try { control(args, nullptr, nullptr, timeout); }
    catch (const std::exception&) {}
}

fs::path resolve_scope(const std::string& unit) {
    std::string group;
    if (control({"systemctl", "--user", "show", unit, "--property=ControlGroup", "--value"}, &group) != 0)
        return {};
    const fs::path relative(trim(std::move(group)));
    if (!relative.is_absolute() || relative.filename() != unit) return {};
    for (const auto& component : relative) if (component == "..") return {};
    const auto scope = cgroup_root / relative.relative_path();
    return fs::is_directory(scope) ? scope : fs::path{};
}

void write_control(const fs::path& path, const char* value) {
    int descriptor = ::open(path.c_str(), O_WRONLY | O_CLOEXEC);
    if (descriptor < 0) throw fs::filesystem_error(
        "open cgroup control", path, std::error_code(errno, std::generic_category()));
    try { send_bytes(descriptor, value, std::strlen(value), true); }
    catch (...) { close_fd(descriptor); throw; }
    close_fd(descriptor);
}

void stop_timers(const std::string& unit, bool services) {
    const auto freeze = timer_name("freeze", unit);
    const auto thaw = timer_name("thaw", unit);
    quiet_control({"systemctl", "--user", "stop", freeze + ".timer", thaw + ".timer"});
    if (services) quiet_control({"systemctl", "--user", "stop", freeze + ".service", thaw + ".service",
        "trading-immediate-" + unit.substr(0, unit.size() - 6) + ".service"});
}
}  // namespace guard
