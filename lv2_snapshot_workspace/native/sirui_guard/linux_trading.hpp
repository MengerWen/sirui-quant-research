#pragma once

#include "linux_process.hpp"

#include <array>
#include <memory>

namespace guard {
class TradingBackup {
public:
    TradingBackup(const Options& options, std::string unit, fs::path scope, fs::path log);
    ~TradingBackup();
    void tick();
    const Json& status() const { return status_; }
private:
    struct Worker {
        std::unique_ptr<Process> process;
        std::size_t attempt = 0;
        Moment retry{};
    };
    void check();
    void launch(std::size_t action, Moment moment, const char* reason);
    void failed(std::size_t action, Moment moment, const std::string& error);

    const Options& options_;
    std::string unit_;
    fs::path scope_, log_;
    std::array<Worker, 2> workers_;
    Json status_;
    std::optional<Moment> armed_day_;
};

void schedule_timers(const Options& options, const std::string& unit, const fs::path& log);
void wait_for_window(const Options& options, double& wait);
}  // namespace guard
