#pragma once
#include "cli.hpp"

int run_cli(const std::vector<std::string>& args);

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    try {
        std::vector<std::string> args;
        for (int i = 1; i < argc; ++i) {
#ifdef _WIN32
            args.push_back(research::utf8(std::filesystem::path(argv[i])));
#else
            args.emplace_back(argv[i]);
#endif
        }
        return run_cli(args);
    } catch (const std::invalid_argument& error) {
        std::cerr << error.what() << '\n';
        return 2;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
