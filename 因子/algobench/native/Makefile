CXX ?= g++
BIN_DIR ?= ../../../.local-output/native/bin
SELECTOR := $(BIN_DIR)/select_open5m_calibration_benchmark_day
FITTER := $(BIN_DIR)/fit_open5m_kernel_scales

.PHONY: all
all: $(SELECTOR) $(FITTER)

$(FITTER): CPPFLAGS += -DFIT_SOURCE_HASH=$(shell sha256sum fit_open5m_kernel_scales.cpp | cut -d' ' -f1) -DFIT_HEADER_HASH=$(shell sha256sum ../../../third_party/nlohmann-json/json.hpp | cut -d' ' -f1)

$(SELECTOR) $(FITTER): $(BIN_DIR)/%: %.cpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"
