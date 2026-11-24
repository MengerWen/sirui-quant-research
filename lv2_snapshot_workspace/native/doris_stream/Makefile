BUILD ?= build
CMAKE_ARGS ?= -DCMAKE_BUILD_TYPE=Release
JOBS ?= 4

.PHONY: all test
all:
	cmake -S . -B "$(BUILD)" $(CMAKE_ARGS)
	cmake --build "$(BUILD)" --parallel $(JOBS)

test: all
	ctest --test-dir "$(BUILD)" --output-on-failure
