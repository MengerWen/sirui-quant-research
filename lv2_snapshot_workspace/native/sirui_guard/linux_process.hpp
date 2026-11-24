#pragma once

#include "contract.hpp"

#include <functional>
#include <map>

namespace guard {
using Environment = std::map<std::string, std::string>;

class Process {
public:
    Process(const Args& args, bool group = false, const fs::path& log = {},
            bool capture = false, const Environment& overrides = {});
    Process(const Process&) = delete;
    Process& operator=(const Process&) = delete;
    ~Process();
    int pid() const { return pid_; }
    bool pump();
    void await_output(double timeout) const;
    std::optional<int> poll();
    std::optional<int> wait(double timeout, bool interruptible = true);
    void signal(int signum, bool group = false) const;
    std::string stdout_text, stderr_text;
private:
    int pid_ = -1;
    int output_ = -1;
    int error_ = -1;
    int log_ = -1;
    bool capture_;
    std::optional<int> status_;
};

struct Signal : std::exception {
    explicit Signal(int number) : number(number) {}
    int number;
};

class SignalHandlers {
public:
    SignalHandlers();
    ~SignalHandlers();
    SignalHandlers(const SignalHandlers&) = delete;
    SignalHandlers& operator=(const SignalHandlers&) = delete;
};

void check_signal();
void sleep_for(double seconds);
int control(const Args& args, std::string* output = nullptr, std::string* error = nullptr,
            double timeout = 5);
void quiet_control(const Args& args, double timeout = 5) noexcept;
fs::path resolve_scope(const std::string& unit);
void write_control(const fs::path& path, const char* value);
void stop_timers(const std::string& unit, bool services);
}  // namespace guard
