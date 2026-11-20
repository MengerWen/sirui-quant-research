#include "page_core.hpp"
#include "page_stock_stream.hpp"

#include <string_view>

int main(int argc, char** argv) {
    if (argc > 1 && std::string_view(argv[1]) == "opening-stock-stream") return run_opening_stock_stream(argc, argv);
    return szse344_page_run_cli(argc, argv);
}
