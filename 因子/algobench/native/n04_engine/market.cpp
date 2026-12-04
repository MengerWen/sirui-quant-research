#include "market.hpp"

#include <chrono>
#include <tuple>

namespace n04::v2 {
void check_date(Text date) {
    require(date.size() == 10 && date[4] == '-' && date[7] == '-', "Invalid ISO trading date");
    const auto digits = [](Text part) {
        unsigned value = 0;
        for (const auto ch : part) {
            require(ch >= '0' && ch <= '9', "Invalid ISO trading date");
            value = 10 * value + static_cast<unsigned>(ch - '0');
        }
        return value;
    };
    const auto year = digits(date.substr(0, 4));
    require(year > 0 && std::chrono::year_month_day(std::chrono::year(static_cast<int>(year)),
        std::chrono::month(digits(date.substr(5, 2))), std::chrono::day(digits(date.substr(8, 2)))).ok(),
        "Invalid ISO trading date");
}

namespace {
class Cursor {
public:
    explicit Cursor(const SignedFile& file) : stream_(file) { advance(); }
    int field(Text name, bool required = true) const {
        const auto id = stream_.type().GetFieldIndex(name);
        require(id >= 0 || (!required && stream_.type().GetAllFieldIndices(name).empty()),
                "Missing or duplicate column: " + std::string(name));
        return id;
    }
    explicit operator bool() const { return static_cast<bool>(batch_); }
    void advance() {
        if (batch_ && ++row_ < batch_->num_rows()) return;
        do { batch_ = stream_.next(); } while (batch_ && batch_->num_rows() == 0);
        row_ = 0;
    }
    Text text(int id, Text name) const { return column_text(column(id), row_, name); }
    Row integer(int id, Text name) const { return column_integer(column(id), row_, name); }
    double number(int id, Text name) const { return id < 0 ? nan : column_number(column(id), row_, name); }
    bool flag(int id) const { return column_flag(column(id), row_); }
    bool present(int id) const { return id >= 0 && column(id).IsValid(row_); }
    std::vector<std::string> column_names() const { return stream_.type().field_names(); }
    Row identifier(int id, Text name) const {
        const auto& values = column(id);
        if (values.type_id() == arrow::Type::INT32 && values.IsValid(row_))
            return static_cast<const arrow::Int32Array&>(values).Value(row_);
        return integer(id, name);
    }
private:
    const arrow::Array& column(int id) const { return *batch_->column(id); }
    BatchStream stream_;
    std::shared_ptr<arrow::RecordBatch> batch_;
    Row row_ = 0;
};

std::size_t index_of(const std::vector<std::string>& codes, Text code) {
    const auto found = std::lower_bound(codes.begin(), codes.end(), code);
    require(found != codes.end() && *found == code, "Stock outside price-day grid: " + std::string(code));
    return static_cast<std::size_t>(found - codes.begin());
}

void check_clock(Row value) { require(value >= 0 && value < day_ns, "Clock outside trading day"); }

struct DayRows : Cursor {
    explicit DayRows(const SignedFile& file) : Cursor(file) {
        for (std::size_t i = 0;; ++i) {
            const auto column = field("barra_" + std::to_string(i), false);
            if (column < 0) break;
            barra.push_back(column);
        }
        for (const auto& field_name : column_names())
            if (field_name.starts_with("weight_")) index_weights.emplace(field_name, field(field_name));
    }
    int date = field("date"), code = field("code"), factor = field("factor"), open = field("open"),
        close = field("close"), prior = field("prev_close"), weight = field("weight"), reference = field("reference"),
        up = field("limit_up", false), down = field("limit_down", false), executable = field("executable"),
        member = field("member"), retired = field("retired");
    int risk_date = field("risk_date", false), industry = field("industry_id", false),
        mcap = field("log_mcap", false), adv = field("adv_20d_yuan", false),
        depth = field("historical_depth_shares", false), participation = field("historical_participation", false),
        beta = field("beta", false), index_liquidity = field("index_liquidity_weight", false),
        market_liquidity = field("market_liquidity_weight", false), ordinal = field("trading_day", false);
    std::vector<int> barra;
    std::map<std::string, int, std::less<>> index_weights;

    DayPrice price(Text decision_date) const {
        DayPrice result{number(factor, "factor"), number(open, "open"), number(close, "close"),
            number(prior, "prev_close"), number(weight, "weight"), number(reference, "reference"),
            number(up, "limit_up"), number(down, "limit_down"), flag(executable), flag(member), flag(retired)};
        require(positive(result.factor), "Invalid corporate-action factor");
        require(!present(weight) || (std::isfinite(result.weight) && result.weight >= 0.), "Invalid rebalance weight");
        require((std::isnan(result.limit_up) || positive(result.limit_up)) &&
            (std::isnan(result.limit_down) || positive(result.limit_down)) && !(result.limit_up < result.limit_down),
            "Invalid exchange price limits");
        if (present(risk_date)) {
            result.risk_date = text(risk_date, "risk_date");
            check_date(result.risk_date);
            require(result.risk_date < decision_date, "PIT violation: risk_date must precede trading date");
        }
        if (present(industry)) result.industry = identifier(industry, "industry_id");
        result.log_mcap = number(mcap, "log_mcap");
        result.adv = number(adv, "adv_20d_yuan");
        result.historical_depth = number(depth, "historical_depth_shares");
        result.historical_participation = number(participation, "historical_participation");
        result.beta = number(beta, "beta");
        result.index_liquidity_weight = number(index_liquidity, "index_liquidity_weight");
        result.market_liquidity_weight = number(market_liquidity, "market_liquidity_weight");
        for (int col : barra) result.barra.push_back(number(col, "Barra exposure"));
        for (const auto& [name, col] : index_weights) {
            if (!present(col)) continue;
            const auto w = number(col, name);
            require(std::isfinite(w) && w >= 0., "Invalid signed index weight");
            result.index_weights.emplace(name, w);
        }
        return result;
    }
};

struct SignalRows : Cursor {
    explicit SignalRows(const SignedFile& file) : Cursor(file) {}
    int date = field("date"), code = field("code"), clock = field("decision_ns"), horizon = field("horizon_id"),
        role = field("role"), score = field("score"), alpha = field("alpha_bp", false), gate = field("gate_prob", false),
        value = field("settled_return", false), available = field("label_available_at_ns", false),
        available_date = field("label_available_date", false),
        snapshot = field("snapshot_clock", false), limit = field("limit_price", false);

    Signal signal(const std::vector<std::string>& codes, Text decision_date) const {
        const auto action = text(role, "role");
        require(action == "entry" || action == "exit" || action == "gate" || action == "calibration", "Unknown signal role");
        const auto cutoff = integer(clock, "decision_ns");
        check_clock(cutoff);
        Signal result{cutoff, index_of(codes, text(code, "code")), std::string(text(horizon, "horizon_id")),
            action == "entry" ? Role::entry : action == "exit" ? Role::exit : action == "gate" ? Role::gate : Role::calibration,
            number(score, "score"), number(alpha, "alpha_bp"), number(gate, "gate_prob"), number(limit, "limit_price"),
            {}, {}};
        require(!result.horizon.empty() && std::isfinite(result.score), "Invalid signal score or horizon");
        require((!present(alpha) || std::isfinite(result.alpha_bp)) &&
            (!present(gate) || (result.gate_prob >= 0. && result.gate_prob <= 1.)) &&
            (!present(limit) || positive(result.limit_price)), "Invalid optional signal value");
        require(present(value) == present(available), "Settled return requires a label availability timestamp");
        require(available_date < 0 || present(value) == present(available_date),
                "Settled return requires a complete label availability timestamp");
        if (present(value)) {
            result.label = SettledLabel{number(value, "settled_return"), integer(available, "label_available_at_ns"),
                std::string(available_date < 0 ? decision_date : text(available_date, "label_available_date"))};
            result.label->before({decision_date, cutoff});
        }
        require(result.role != Role::calibration || result.label.has_value(), "Calibration row requires a settled label");
        if (present(snapshot)) {
            result.snapshot_clock = integer(snapshot, "snapshot_clock");
            require(*result.snapshot_clock >= 0 && *result.snapshot_clock < cutoff,
                    "PIT violation: snapshot clock must be strictly before decision_ns");
        }
        return result;
    }
};

struct RegimeRows : Cursor {
    explicit RegimeRows(const SignedFile& file) : Cursor(file) {}
    int date = field("date");
    DayInput::Regime read(Text decision_date) const {
        DayInput::Regime result{std::string(text(field("prior_date"), "prior_date")),
            number(field("activity"), "activity"), number(field("volatility"), "volatility"),
            number(field("crowding"), "crowding"), number(field("benchmark_close", false), "benchmark_close")};
        check_date(result.prior_date);
        require(result.prior_date < decision_date, "PIT violation: regime prior_date must precede trading date");
        for (double value : {result.activity, result.volatility, result.crowding})
            require(value >= 0. && value <= 1., "Regime inputs must be normalized to [0,1]");
        return result;
    }
};

struct FuturesRows : Cursor {
    explicit FuturesRows(const SignedFile& file) : Cursor(file) {}
    int date = field("date");
    DayInput::Future read() const {
        DayInput::Future result{std::string(text(field("contract"), "contract")), number(field("close"), "close"),
            number(field("settle"), "settle"), number(field("multiplier"), "multiplier"),
            number(field("margin_rate"), "margin_rate"), number(field("roll_cost_bp"), "roll_cost_bp"),
            number(field("old_settle", false), "old_settle"), flag(field("is_roll_day"))};
        require(!result.contract.empty() && positive(result.close) && positive(result.settle) &&
            positive(result.multiplier) && result.margin_rate > 0. && result.margin_rate <= 1. &&
            std::isfinite(result.roll_cost_bp) && result.roll_cost_bp >= 0., "Invalid signed futures mark");
        return result;
    }
};

struct QuoteColumns { int bid_price, bid_qty, ask_price, ask_qty; };

struct MarketRows : Cursor {
    explicit MarketRows(const SignedFile& file) : Cursor(file) {
        for (std::size_t i = 0; i < columns.size(); ++i) {
            const auto level = std::to_string(i + 1);
            const QuoteColumns q{field("bid_price_" + level, false), field("bid_qty_" + level, false),
                                 field("ask_price_" + level, false), field("ask_qty_" + level, false)};
            const auto count = (q.bid_price >= 0) + (q.bid_qty >= 0) + (q.ask_price >= 0) + (q.ask_qty >= 0);
            if (!count) continue;
            require(count == 4 && i == levels, "Incomplete or noncontiguous order-book schema");
            columns[levels++] = q;
        }
        require(levels == 1 || levels == 5 || levels == 10, "Order book must have 1, 5 or 10 levels");
    }
    int date = field("date"), code = field("code"), clock = field("clock"), last = field("last_price"),
        volume = field("total_volume"), turnover = field("total_turnover");
    std::array<QuoteColumns, 10> columns{};
    std::size_t levels = 0;

    Quote quote(int price_id, int qty_id) const {
        const double price = number(price_id, "quote price"), quantity = number(qty_id, "quote quantity");
        return positive(price) && positive(quantity) ? Quote{price, shares_floor(quantity)} : Quote{};
    }

    Snapshot snapshot() const {
        Snapshot result{integer(clock, "clock"), number(last, "last_price"), {}};
        check_clock(result.clock);
        result.book.levels = levels;
        double bid = std::numeric_limits<double>::infinity(), ask = 0.;
        for (std::size_t i = 0; i < levels; ++i) {
            const auto& q = columns[i];
            const auto b = result.book.bids[i] = quote(q.bid_price, q.bid_qty);
            const auto a = result.book.asks[i] = quote(q.ask_price, q.ask_qty);
            if (positive(b.price)) {
                require(b.price < bid, "Bid levels must be strictly descending");
                bid = b.price;
            }
            if (positive(a.price)) {
                require(a.price > ask, "Ask levels must be strictly ascending");
                ask = a.price;
            }
        }
        return result;
    }
};
}  // namespace

const Snapshot& checked_prior(const Snapshot& snapshot, Row decision_ns) {
    check_clock(decision_ns);
    require(snapshot.clock >= 0 && snapshot.clock < decision_ns,
            "PIT violation: snapshot clock must be strictly before decision_ns");
    return snapshot;
}

double SettledLabel::before(Row decision_ns) const {
    check_clock(decision_ns);
    require(std::isfinite(value) && available_at >= 0 && available_at < decision_ns,
            "PIT violation: label_available_at_ns must be strictly before decision_ns");
    return value;
}

double SettledLabel::before(DecisionTime decision) const {
    check_date(decision.date);
    check_date(available_date);
    check_clock(decision.clock);
    require(std::isfinite(value) && available_at >= 0 && available_at < day_ns &&
            (available_date < decision.date || (available_date == decision.date && available_at < decision.clock)),
            "PIT violation: label_available_at_ns and date must be strictly before decision");
    return value;
}

const Snapshot* MarketDay::before(std::size_t stock, Row decision_ns) const {
    check_clock(decision_ns);
    const auto& ticks = stocks_.at(stock);
    const auto found = std::lower_bound(ticks.begin(), ticks.end(), decision_ns,
        [](const MarketTick& tick, Row clock) { return tick.quote.clock < clock; });
    return found == ticks.begin() ? nullptr : &checked_prior(std::prev(found)->quote, decision_ns);
}

Row MarketDay::snapshot_count() const {
    Row count = 0;
    for (const auto& stock : stocks_) count += static_cast<Row>(stock.size());
    return count;
}

struct DayStreamReader::Input {
    explicit Input(InputFiles sources)
        : files(std::move(sources)), days(files.days), signals(files.signals) {
        if (files.regime) regime.emplace(*files.regime);
        if (files.futures) futures.emplace(*files.futures);
        advance_shard();
    }

    void advance_shard() {
        while (!market || !*market) {
            market.reset();
            if (shard == files.market_shards.size()) return;
            market.emplace(files.market_shards[shard++]);
        }
    }

    void read_market(DayInput& day) {
        std::vector<std::vector<MarketTick>> stocks(day.codes.size());
        std::size_t previous_stock = 0;
        double previous_volume = nan, previous_turnover = nan;
        std::string code_cache;
        while (market && market->text(market->date, "date") == day.date) {
            const auto code = market->text(market->code, "code");
            require(!code.empty(), "Empty market code");
            const auto stock = code == code_cache ? previous_stock : index_of(day.codes, code);
            require(stock >= previous_stock, "Market rows must be sorted by date, code, clock");
            auto& ticks = stocks[stock];
            auto snapshot = market->snapshot();
            TapeBucket tape{snapshot.clock};
            const double volume = market->number(market->volume, "total_volume");
            const double turnover = market->number(market->turnover, "total_turnover");
            if (!ticks.empty()) {
                const auto& prev = ticks.back().quote;
                require(prev.clock < snapshot.clock, "Market clock must be strictly increasing per stock and day");
                tape = tape_bucket(prev.clock, snapshot.clock, prev.last, snapshot.last,
                    volume - previous_volume, turnover - previous_turnover);
            }
            ticks.push_back({std::move(snapshot), tape});
            if (code != code_cache) code_cache = code;
            previous_stock = stock;
            previous_volume = volume;
            previous_turnover = turnover;
            market->advance();
            advance_shard();
        }
        require(!market || market->text(market->date, "date") > day.date, "Market date outside sorted price-day calendar");
        day.market = MarketDay(std::move(stocks));
    }

    InputFiles files;
    DayRows days;
    SignalRows signals;
    std::optional<MarketRows> market;
    std::optional<RegimeRows> regime;
    std::optional<FuturesRows> futures;
    std::size_t shard = 0;
    std::string previous_date;
    Row previous_ordinal = 0;
};

DayStreamReader::DayStreamReader(InputFiles files) : input_(std::make_unique<Input>(std::move(files))) {}
DayStreamReader::~DayStreamReader() = default;

std::optional<DayInput> DayStreamReader::next() {
    auto& source = *input_;
    auto& days = source.days;
    auto& signals = source.signals;
    if (!days) {
        require(!source.previous_date.empty(), "No price days");
        require(!signals && !source.market && (!source.regime || !*source.regime) &&
                (!source.futures || !*source.futures), "Input dates extend beyond price-day calendar");
        return std::nullopt;
    }
    DayInput day;
    day.date = days.text(days.date, "date");
    check_date(day.date);
    require(day.date > source.previous_date, "Price days must be strictly increasing");
    source.previous_date = day.date;
    day.trading_calendar = source.files.trading_calendar;
    if (!day.trading_calendar.empty()) {
        const auto date = std::lower_bound(day.trading_calendar.begin(), day.trading_calendar.end(), day.date);
        require(date != day.trading_calendar.end() && *date == day.date, "Price date outside signed trading calendar");
        day.trading_day = 1 + (date - day.trading_calendar.begin());
    } else day.trading_day = days.present(days.ordinal) ? days.integer(days.ordinal, "trading_day") : source.previous_ordinal + 1;
    require(day.trading_day > source.previous_ordinal && day.trading_day < std::numeric_limits<Row>::max() - day_ns,
            "Invalid trading-day ordinal");
    source.previous_ordinal = day.trading_day;
    day.rebalance = days.present(days.weight);
    do {
        const auto code = days.text(days.code, "code");
        require(!code.empty() && (day.codes.empty() || day.codes.back() < code), "Price-day codes must be unique and sorted");
        require(days.present(days.weight) == day.rebalance, "Incomplete rebalance weights");
        day.codes.emplace_back(code);
        require(!days.present(days.ordinal) || days.integer(days.ordinal, "trading_day") == day.trading_day,
                "Inconsistent trading-day ordinal");
        day.prices.push_back(days.price(day.date));
        if (!day.trading_calendar.empty() && !day.prices.back().risk_date.empty()) {
            require(day.trading_day > 1 && day.prices.back().risk_date ==
                day.trading_calendar[static_cast<std::size_t>(day.trading_day - 2)],
                "PIT violation: risk_date must be the preceding trading date");
        }
        days.advance();
    } while (days && days.text(days.date, "date") == day.date);

    while (signals && signals.text(signals.date, "date") == day.date) {
        auto signal = signals.signal(day.codes, day.date);
        if (!day.signals.empty()) {
            const auto& prior = day.signals.back();
            require(std::tie(prior.decision_ns, prior.stock) <= std::tie(signal.decision_ns, signal.stock),
                    "Signals must be sorted by date, decision_ns, code");
        }
        day.signals.push_back(std::move(signal));
        signals.advance();
    }
    require(!signals || signals.text(signals.date, "date") > day.date, "Signal date outside sorted price-day calendar");
    const auto key = [](const Signal& s) { return std::tie(s.decision_ns, s.stock, s.role, s.horizon); };
    std::sort(day.signals.begin(), day.signals.end(), [&](const Signal& a, const Signal& b) { return key(a) < key(b); });
    require(std::adjacent_find(day.signals.begin(), day.signals.end(), [&](const Signal& a, const Signal& b) {
        return key(a) == key(b);
    }) == day.signals.end(), "Duplicate signal identity");
    source.read_market(day);
    const auto read_extra = [&](auto& rows, auto& value, auto read) {
        if (!rows || !*rows) return;
        if (rows->text(rows->date, "date") == day.date) {
            value = read(*rows);
            rows->advance();
        }
        require(!*rows || rows->text(rows->date, "date") > day.date, "Extra input dates must match price calendar");
    };
    read_extra(source.regime, day.regime, [&](const RegimeRows& rows) { return rows.read(day.date); });
    if (day.regime && !day.trading_calendar.empty()) {
        require(day.trading_day > 1 && day.regime->prior_date ==
            day.trading_calendar[static_cast<std::size_t>(day.trading_day - 2)],
            "PIT violation: regime prior_date must be the preceding trading date");
    }
    read_extra(source.futures, day.future, [](const FuturesRows& rows) { return rows.read(); });
    for (const auto& signal : day.signals) {
        if (!signal.snapshot_clock) continue;
        const auto* snapshot = day.market.before(signal.stock, signal.decision_ns);
        require(snapshot && snapshot->clock == *signal.snapshot_clock, "Signed snapshot clock differs from latest PIT quote");
    }
    return day;
}
}  // namespace n04::v2
