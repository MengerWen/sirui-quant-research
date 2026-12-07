#pragma once

#include "doris_stream.hpp"

namespace sirui::doris_stream {

// A fixed Dev-only, full-projection, range scan. No securities are emitted.
Plan day_telemetry_plan(const std::string& day);

class DayTelemetry {
public:
    explicit DayTelemetry(const std::string& day);
    ~DayTelemetry();
    DayTelemetry(const DayTelemetry&) = delete;
    DayTelemetry& operator=(const DayTelemetry&) = delete;

    void consume(const Stock& stock);
    void observe_query(const Query& query, const Metrics& metrics, bool split);
    Json finish(const Metrics& metrics) const;

private:
    struct State;
    std::unique_ptr<State> state_;
};

} // namespace sirui::doris_stream
