#include "driver.hpp"

#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

namespace sse340::driver {
namespace {

void system_check(int error, const char* operation) {
    if (error) throw std::system_error(error, std::generic_category(), operation);
}

struct Descriptor {
    int value = -1;
    ~Descriptor() { close(); }
    void close() {
        if (value >= 0) ::close(std::exchange(value, -1));
    }
};

void pipe(Descriptor& reader, Descriptor& writer) {
    int descriptors[2];
    if (pipe2(descriptors, O_CLOEXEC)) system_check(errno, "create stock stream pipe");
    reader.value = descriptors[0];
    writer.value = descriptors[1];
}

void write_all(int fd, const void* bytes, std::size_t size) {
    auto remaining = std::string_view(static_cast<const char*>(bytes), size);
    while (!remaining.empty()) {
        const auto count = write(fd, remaining.data(), remaining.size());
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) system_check(errno, "write stock request");
        if (!count) throw std::runtime_error("stock request write made no progress");
        remaining.remove_prefix(count);
    }
}

bool read_all(int fd, void* bytes, std::size_t size) {
    auto* cursor = static_cast<char*>(bytes);
    while (size) {
        const auto count = read(fd, cursor, size);
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) system_check(errno, "read stock response");
        if (!count) {
            if (cursor == bytes) return false;
            throw std::runtime_error("truncated stock response");
        }
        cursor += count;
        size -= count;
    }
    return true;
}

}  // namespace

struct Probe::Process {
    Descriptor input, output;
    pid_t child = -1;
    std::optional<int> exit;
    std::uint64_t sent = 0, received = 0;
};

Probe::Probe(const fs::path& path, std::vector<std::string> arguments) : process_(std::make_unique<Process>()) {
    Descriptor child_input, child_output;
    pipe(child_input, process_->input);
    pipe(process_->output, child_output);
    struct Actions {
        posix_spawn_file_actions_t value;
        Actions() { system_check(posix_spawn_file_actions_init(&value), "initialize probe process"); }
        ~Actions() { posix_spawn_file_actions_destroy(&value); }
    } actions;
    system_check(posix_spawn_file_actions_adddup2(&actions.value, child_input.value, STDIN_FILENO), "set probe stdin");
    system_check(posix_spawn_file_actions_adddup2(&actions.value, child_output.value, STDOUT_FILENO), "set probe stdout");
    arguments.insert(arguments.begin(), path.string());
    std::vector<char*> argv;
    for (auto& arg : arguments) argv.push_back(arg.data());
    argv.push_back(nullptr);
    system_check(posix_spawn(&process_->child, path.c_str(), &actions.value, nullptr, argv.data(), environ),
                 "launch opening-stock-stream");
}

Probe::~Probe() {
    if (process_->exit) return;
    stop();
    close_input();
    try { wait(); } catch (const std::exception&) {}
}

void Probe::send(const StreamHeader& header, const ds::Envelope& pages) {
    write_all(process_->input.value, header.data(), sizeof(header));
    for (const auto& buffer : pages.segments) write_all(process_->input.value, buffer->data(), buffer->size());
    process_->sent += sizeof(header) + pages.size;
}

bool Probe::receive(StreamHeader& header, StreamTimings& timings, std::string& payload) {
    if (!read_all(process_->output.value, header.data(), sizeof(header))) return false;
    require(header[1] <= 2 && header[2] > 0 && header[2] <= (header[1] ? 4096 : stream_max_reply),
        "invalid stock response header");
    if (!header[1]) require(read_all(process_->output.value, timings.data(), sizeof(timings)), "missing stock timings");
    payload.resize(header[2]);
    require(read_all(process_->output.value, payload.data(), payload.size()), "missing stock response payload");
    process_->received += sizeof(header) + (header[1] ? 0 : sizeof(timings)) + payload.size();
    return true;
}

std::uint64_t Probe::pipe_bytes() const { return process_->sent + process_->received; }

void Probe::close_input() { process_->input.close(); }
void Probe::stop() noexcept { if (process_->child > 0) kill(process_->child, SIGKILL); }

int Probe::wait() {
    if (process_->exit) return *process_->exit;
    int status = 0;
    while (waitpid(process_->child, &status, 0) < 0) {
        if (errno != EINTR) system_check(errno, "wait for stock stream");
    }
    process_->exit = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
    return *process_->exit;
}

}  // namespace sse340::driver
