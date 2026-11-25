#include "calibration.hpp"

#include <iostream>

int main(int argc, char** argv) {
    using namespace szse_calibration;
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") {
            const auto manifest = fs::absolute(fs::u8path(argv[2]));
            std::cout << calibrate(read_json(manifest), manifest).dump() << '\n';
        } else if (argc == 3 && std::string_view(argv[1]) == "verify") {
            const auto store = publication::file_store(fs::absolute(fs::u8path(argv[2])));
            std::cout << verify_output(*store, "").dump() << '\n';
        } else {
            std::cerr << "usage: szse-calibration run MANIFEST.json | verify OBJECT_DIRECTORY\n";
            return 2;
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "szse-calibration: " << error.what() << '\n';
        return 1;
    }
}
