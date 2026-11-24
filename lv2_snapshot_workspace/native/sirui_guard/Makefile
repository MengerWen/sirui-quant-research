BUILD ?= ../../../.local-build/sirui-guard
CMAKE ?= cmake
CTEST ?= ctest

.PHONY: all test
all:
	$(CMAKE) -S . -B "$(BUILD)" -DCMAKE_BUILD_TYPE=Release
	$(CMAKE) --build "$(BUILD)" --config Release

test: all
	cd "$(BUILD)" && $(CTEST) -C Release --output-on-failure
