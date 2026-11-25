#include "calibration.hpp"

#include <iostream>

int main(int argc, char** argv) {
    using namespace sse_calibration;
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") {
            const auto path = fs::absolute(fs::u8path(argv[2]));
            std::cout << calibrate(read_json(path), path).dump() << '\n';
        } else if (argc == 3 && std::string_view(argv[1]) == "verify") {
            const auto store = objects::file_store(fs::absolute(fs::u8path(argv[2])));
            std::cout << verify_output(*store).dump() << '\n';
        } else {
            std::cerr << "usage: sse-calibration run JOB.json | verify OBJECT_DIRECTORY\n";
            return 2;
        }
    } catch (const std::exception& error) {
        std::cerr << "sse-calibration: " << error.what() << '\n';
        return 1;
    }
}
