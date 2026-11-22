CXX ?= g++
BIN_DIR ?= ../../../.local-output/native/bin
SELECTOR := $(BIN_DIR)/select_open5m_calibration_benchmark_day

.PHONY: all
all: $(SELECTOR)

$(SELECTOR): select_open5m_calibration_benchmark_day.cpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) -O3 -std=c++17 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"
