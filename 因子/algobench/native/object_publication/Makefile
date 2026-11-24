CMAKE ?= cmake
BUILD_DIR ?= build
CMAKE_FLAGS ?=

.PHONY: all test
all:
	$(CMAKE) -S . -B "$(BUILD_DIR)" -DCMAKE_BUILD_TYPE=Release $(CMAKE_FLAGS)
	$(CMAKE) --build "$(BUILD_DIR)" --config Release

test: all
	ctest --test-dir "$(BUILD_DIR)" -C Release --output-on-failure
