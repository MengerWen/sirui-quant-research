CXX ?= g++
BIN_DIR ?= ../../../.local-output/native/bin
SELECTOR := $(BIN_DIR)/select_open5m_calibration_benchmark_day
INTERVAL := $(BIN_DIR)/calibrate_szse_interval
FITTER := $(BIN_DIR)/fit_open5m_kernel_scales
CLOCK := $(BIN_DIR)/libsse_clock_support.so
FACTOR_LAB_OFI := $(BIN_DIR)/libfactor_lab_ofi_l1.so
STOCK_SCALES := $(BIN_DIR)/stock_structural_scales
DORIS_SQL := $(BIN_DIR)/doris_select
DORIS_SQL_LIBRARY := $(BIN_DIR)/libdoris_select.so
PAGE_GROUP := $(BIN_DIR)/libcode_page_groups.so
INTRADAY_COUNTS := $(BIN_DIR)/libszse_intraday_counts.so
INTRADAY_SUMMARY := $(BIN_DIR)/summarize_szse_intraday_preflight
INTRADAY_COLLECTOR := $(BIN_DIR)/collect_szse_intraday_workload
DORIS_PREPARED := $(BIN_DIR)/doris_prepared_mysql
L2_NATIVE := ../../../lv2_snapshot_workspace/native
JOURNAL := $(BIN_DIR)/append_jsonl
JOURNAL_LIBRARY := $(BIN_DIR)/libsirui_jsonl.so
AUCTION := $(BIN_DIR)/indicative_auction
AUCTION_LIBRARY := $(BIN_DIR)/libindicative_auction.so
AUCTION_SOURCE := ../../../lv2_snapshot_workspace/native/indicative_auction.cpp
SNAPSHOT_GRID := $(BIN_DIR)/snapshot_grid
SNAPSHOT_GRID_LIBRARY := $(BIN_DIR)/libsnapshot_grid.so
SNAPSHOT_GRID_SOURCE := ../../../lv2_snapshot_workspace/native/snapshot_grid.cpp
TRADING_WINDOW := $(BIN_DIR)/trading_window
TRADING_WINDOW_LIBRARY := $(BIN_DIR)/libtrading_window.so
TRADING_WINDOW_SOURCES := $(L2_NATIVE)/trading_window.cpp $(L2_NATIVE)/trading_window_core.hpp ../../../third_party/nlohmann-json/json.hpp
SSE_PHASE_STATUS := $(BIN_DIR)/sse_phase_status
SSE_PHASE_STATUS_LIBRARY := $(BIN_DIR)/libsse_phase_status.so
SSE_ORDER_LEDGER := $(BIN_DIR)/libsse_order_ledger.so
PARQUET_FITTER := $(BIN_DIR)/fit_open5m_kernel_parquet
PANEL_MERGER := $(BIN_DIR)/merge_factor_panels
FACTOR_LAB_PANEL := $(BIN_DIR)/factor_lab_ofi
ARROW_COMPUTE_LIBS ?= -larrow_compute
PARQUET_CFLAGS ?= $(shell pkg-config --cflags arrow parquet openssl)
PARQUET_LIBS ?= $(shell pkg-config --libs arrow parquet openssl)
DORIS_MYSQL_CFLAGS ?= $(shell pkg-config --cflags mysqlclient)
DORIS_MYSQL_LIBS ?= $(shell pkg-config --libs mysqlclient)

.PHONY: all check-assignment-bounds
all: $(SELECTOR) $(INTERVAL) $(FITTER) $(CLOCK) $(PAGE_GROUP) $(AUCTION) $(AUCTION_LIBRARY) $(JOURNAL) $(JOURNAL_LIBRARY) $(DORIS_SQL) $(DORIS_SQL_LIBRARY) $(STOCK_SCALES) $(FACTOR_LAB_OFI) snapshot-grid trading-window sse-phase-status sse-order-ledger

.PHONY: sse-order-ledger
sse-order-ledger: $(SSE_ORDER_LEDGER)

$(SSE_ORDER_LEDGER): sse_order_ledger.cpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror -fPIC -shared \
	    -DSSE_ORDER_LEDGER_HASH=$$(sha256sum "$<" | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

.PHONY: snapshot-grid
snapshot-grid: $(SNAPSHOT_GRID) $(SNAPSHOT_GRID_LIBRARY)

$(SNAPSHOT_GRID): CPPFLAGS += -DSNAPSHOT_GRID_CLI
$(SNAPSHOT_GRID_LIBRARY): CPPFLAGS += -fPIC -shared
$(SNAPSHOT_GRID) $(SNAPSHOT_GRID_LIBRARY): $(SNAPSHOT_GRID_SOURCE)
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror \
	    -DSNAPSHOT_GRID_SOURCE_HASH=$$(sha256sum "$<" | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

.PHONY: trading-window
trading-window: $(TRADING_WINDOW) $(TRADING_WINDOW_LIBRARY)

$(TRADING_WINDOW): CPPFLAGS += -DTRADING_WINDOW_CLI
$(TRADING_WINDOW_LIBRARY): CPPFLAGS += -fPIC -shared
$(TRADING_WINDOW) $(TRADING_WINDOW_LIBRARY): $(TRADING_WINDOW_SOURCES)
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -Werror \
	    -DTRADING_WINDOW_HASH=$$(cat $^ | sha256sum | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

.PHONY: sse-phase-status
sse-phase-status: $(SSE_PHASE_STATUS) $(SSE_PHASE_STATUS_LIBRARY)

$(SSE_PHASE_STATUS): CPPFLAGS += -DSSE_PHASE_STATUS_CLI
$(SSE_PHASE_STATUS_LIBRARY): CPPFLAGS += -fPIC -shared
$(SSE_PHASE_STATUS) $(SSE_PHASE_STATUS_LIBRARY): sse_phase_status.cpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror \
	    -DSSE_PHASE_STATUS_HASH=$$(sha256sum "$<" | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(FACTOR_LAB_OFI): ../../factor_lab/native/ofi_l1.cpp ../../factor_lab/native/ofi_l1.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math -fPIC -shared "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

check-assignment-bounds:
	@set -eu; bin=$$(mktemp); trap 'rm -f "$$bin"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O2 -std=c++20 -ffp-contract=off -pthread ../tests/native_assignment_bounds.cpp -o "$$bin"; \
	    "$$bin"

$(STOCK_SCALES): stock_structural_scales.cpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror \
	    -DSCALE_SOURCE_HASH=$$(sha256sum "$<" | cut -d' ' -f1) \
	    -DSCALE_JSON_HASH=$$(sha256sum ../../../third_party/nlohmann-json/json.hpp | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(JOURNAL): CPPFLAGS += -DJSONL_CLI
$(JOURNAL_LIBRARY): CPPFLAGS += -fPIC -shared
$(JOURNAL) $(JOURNAL_LIBRARY): ../../../lv2_snapshot_workspace/native/append_jsonl.cpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror \
	    -DJSONL_SOURCE_HASH=$$(sha256sum "$<" | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(AUCTION): CPPFLAGS += -DAUCTION_CLI
$(AUCTION): ../../../third_party/nlohmann-json/json.hpp
$(AUCTION_LIBRARY): CPPFLAGS += -fPIC -shared
$(AUCTION) $(AUCTION_LIBRARY): $(AUCTION_SOURCE)
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror \
	    -DAUCTION_SOURCE_HASH=$$(sha256sum "$(AUCTION_SOURCE)" | cut -d' ' -f1) "$(AUCTION_SOURCE)" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(DORIS_SQL): CPPFLAGS += -DDORIS_SQL_CLI
$(DORIS_SQL_LIBRARY): CPPFLAGS += -fPIC -shared
$(DORIS_SQL) $(DORIS_SQL_LIBRARY): ../../../lv2_snapshot_workspace/native/doris_select.cpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror \
	    -DDORIS_SQL_SOURCE_HASH=$$(sha256sum "$<" | cut -d' ' -f1) \
	    -DDORIS_SQL_JSON_HASH=$$(sha256sum ../../../third_party/nlohmann-json/json.hpp | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(PAGE_GROUP): ../../../lv2_snapshot_workspace/native/code_page_groups.cpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror -fPIC -shared \
	    -DPAGE_GROUP_HASH=$$(sha256sum "$<" | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

.PHONY: szse-intraday-counts
szse-intraday-counts: $(INTRADAY_COUNTS) $(INTRADAY_SUMMARY)

.PHONY: szse-intraday-preflight
szse-intraday-preflight: szse-intraday-counts $(INTRADAY_COLLECTOR)

.PHONY: szse-intraday-preflight-prepared
szse-intraday-preflight-prepared: szse-intraday-preflight $(DORIS_PREPARED)

$(DORIS_PREPARED): $(L2_NATIVE)/doris_prepared_mysql.cpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -Werror $(DORIS_MYSQL_CFLAGS) "$<" -o "$$tmp" $(DORIS_MYSQL_LIBS); \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(INTRADAY_COLLECTOR): $(L2_NATIVE)/collect_szse_intraday_workload.cpp $(L2_NATIVE)/doris_research_page.cpp \
		$(L2_NATIVE)/doris_select.cpp $(L2_NATIVE)/code_page_groups.cpp $(L2_NATIVE)/doris_research_page.hpp \
		$(L2_NATIVE)/trading_window_core.hpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -Werror -pthread $(filter %.cpp,$^) -o "$$tmp" -ldl; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(INTRADAY_COUNTS): ../../../lv2_snapshot_workspace/native/szse_intraday_counts.cpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -Werror -fPIC -shared "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(INTRADAY_SUMMARY): summarize_szse_intraday_preflight.cpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -Werror "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

.PHONY: parquet
parquet: $(PARQUET_FITTER) $(PANEL_MERGER) $(FACTOR_LAB_PANEL)

$(FACTOR_LAB_PANEL): ../../factor_lab/native/ofi_snapshot_parquet.cpp ../../factor_lab/native/ofi_l1.cpp ../../factor_lab/native/ofi_l1.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -ffp-contract=off -fno-fast-math \
	    $(PARQUET_CFLAGS) $(filter %.cpp,$^) -o "$$tmp" $(ARROW_COMPUTE_LIBS) $(PARQUET_LIBS); \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(PANEL_MERGER): merge_factor_panels.cpp kernel_fit_parquet.hpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -fno-fast-math -ffp-contract=off \
	    -DMERGE_SOURCE_HASH=$$(sha256sum "$<" | cut -d' ' -f1) \
	    -DMERGE_JSON_HASH=$$(sha256sum ../../../third_party/nlohmann-json/json.hpp | cut -d' ' -f1) \
	    -DMERGE_PARQUET_HASH=$$(sha256sum kernel_fit_parquet.hpp | cut -d' ' -f1) \
	    $(PARQUET_CFLAGS) "$<" -o "$$tmp" $(PARQUET_LIBS); \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(PARQUET_FITTER): fit_open5m_kernel_scales.cpp kernel_fit_parquet.hpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++20 -Wall -Wextra -fno-fast-math -ffp-contract=off \
	    -DFIT_WITH_PARQUET -DFIT_SOURCE_HASH=$$(sha256sum "$<" | cut -d' ' -f1) \
	    -DFIT_HEADER_HASH=$$(sha256sum ../../../third_party/nlohmann-json/json.hpp | cut -d' ' -f1) \
	    -DFIT_PARQUET_HASH=$$(sha256sum kernel_fit_parquet.hpp | cut -d' ' -f1) \
	    $(PARQUET_CFLAGS) "$<" -o "$$tmp" $(PARQUET_LIBS); \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(CLOCK): sse_clock_support.cpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror -fPIC -shared \
	    -DCLOCK_SOURCE_HASH=$$(sha256sum "$<" | cut -d' ' -f1) "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"

$(FITTER): CPPFLAGS += -DFIT_SOURCE_HASH=$(shell sha256sum fit_open5m_kernel_scales.cpp | cut -d' ' -f1) -DFIT_HEADER_HASH=$(shell sha256sum ../../../third_party/nlohmann-json/json.hpp | cut -d' ' -f1)

$(SELECTOR) $(INTERVAL) $(FITTER): $(BIN_DIR)/%: %.cpp ../../../third_party/nlohmann-json/json.hpp
	mkdir -p "$(BIN_DIR)"
	@set -eu; tmp=$$(mktemp "$@.XXXXXX"); trap 'rm -f "$$tmp"' EXIT; \
	    $(CXX) $(CPPFLAGS) -O3 -std=c++17 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off "$<" -o "$$tmp"; \
	    chmod 755 "$$tmp"; mv -f "$$tmp" "$@"
