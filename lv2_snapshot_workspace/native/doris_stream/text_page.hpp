#pragma once

#include "internal.hpp"

namespace sirui::doris_stream::detail {

enum class TextField { text, integer };

// Pointers and lengths are borrowed from the cursor until append returns.
class TextPage {
public:
    TextPage(const Query&, const Options&, std::span<const TextField>);
    ~TextPage();
    bool append(const char* const* fields, const unsigned long* lengths);
    ReadResult finish(Metrics&);

private:
    struct State;
    std::unique_ptr<State> state_;
};
}
