// Single-threaded stream: one immutable Tape per symbol, one depth ledger per account.
#include "../exec/receipts.hpp"
#include <iostream>

namespace {
using namespace execution;

using Rejected = std::set<std::pair<I, I>>;

struct Symbol {
    Rejected rejected;
    Tape tape;
    std::map<I, Account> accounts;

    Symbol(std::vector<Snapshot> books, bool shanghai, Rejected bad)
        : rejected(std::move(bad)), tape(std::move(books), {}, shanghai) {}
};

// Account::execute has no price argument. Keep its original ladder intact for
// validity/ordering checks, but hide unaffordable quantities before the sweep.
struct LimitMask {
    Ladder* left{};
    std::array<I, 10> held{};

    LimitMask(Account& account, const Request& q, I limit) {
        const auto& tape = account.tape;
        const auto k = tape.first(q.decision);
        if (k == tape.books.size()) return;
        const auto& levels = tape.books[k].levels[q.side];
        left = &account.depth.try_emplace({k, q.side}, levels).first->second;
        for (size_t j = 0; j < levels.size(); ++j) {
            if (!valid(levels[j])) break;
            const auto price = levels[j].price;
            if (q.side ? price < limit * 10000 : price > limit * 10000) {
                held[j] = (*left)[j].qty;
                (*left)[j].qty = 0;
            }
        }
    }

    ~LimitMask() {
        for (size_t j = 0; j < held.size(); ++j)
            if (held[j]) (*left)[j].qty = held[j];
    }
};

Snapshot read_book(Rejected& rejected) {
    using std::cin;
    Snapshot b{};
    bool available{};
    require(bool(cin >> b.e >> b.r >> b.official >> available), "book header");
    if (!available) {
        rejected.emplace(b.e, b.r);
        return b;
    }
    for (int side : {0, 1}) {
        I total{};
        cin >> total;
        require(total >= 0 && total <= INT64_MAX / scale, "total quantity");
        b.total_qty[side] = total * scale;
        for (auto& level : b.levels[side]) {
            I cents{}, qty{};
            cin >> cents >> qty;
            require((cents == 0 && qty == 0) ||
                    (cents > 0 && cents <= 10000000 && qty > 0 && qty <= INT64_MAX / scale),
                    "level units");
            level = {cents * 10000, qty * scale};
        }
    }
    require(bool(cin), "incomplete book");
    return b;
}

void serve() {
    using std::cin;
    using std::cout;
    std::map<std::string, Symbol> symbols;
    std::set<std::pair<I, std::string>> ids;
    std::string day, cmd, stock, id;
    cout << "active-v1" << std::endl;
    while (cin >> cmd) {
        if (cmd == "day") {
            cin >> day;
            validate_day(day);
            symbols.clear();
            ids.clear();
            cout << "ready" << std::endl;
            continue;
        }
        require(!day.empty(), "missing date");
        if (cmd == "load") {
            I n{};
            cin >> stock >> n;
            require(n >= 0 && stock.size() == 10 && (stock.starts_with("XSHG") ||
                    stock.starts_with("XSHE")), "stock key");
            std::vector<Snapshot> books;
            Rejected rejected;
            for (I j = 0; j < n; ++j) books.push_back(read_book(rejected));
            require(symbols.try_emplace(stock, std::move(books), stock.starts_with("XSHG"),
                                        std::move(rejected)).second,
                    "duplicate tape");
            cout << "ready" << std::endl;
            continue;
        }
        require(cmd == "active", "only active requests accepted");
        Request q{};
        I slot{}, limit{};
        cin >> slot >> stock >> id >> q.decision >> q.shares >> q.side >> q.received
            >> q.available >> limit;
        require(bool(cin) && slot > 0 && ids.emplace(slot, id).second &&
                (q.side == 0 || q.side == 1) && limit > 0 && limit <= 10000000 &&
                q.proven() && q.decision < 86400 * sec &&
                q.decision + latency < end_of_session(q.decision), "invalid child");
        auto& symbol = symbols.at(stock);
        auto& account = symbol.accounts.try_emplace(slot, symbol.tape).first->second;
        q.id = static_cast<I>(ids.size());
        LimitMask mask(account, q, limit);
        auto result = account.execute(q, false);
        if (symbol.rejected.contains({result.e, result.r})) {
            require(result.fills.empty(), "invalid depth consumed");
            result.reason = "invalid_depth";
        }
        if (result.reason == "depth_exhausted" &&
            std::any_of(mask.held.begin(), mask.held.end(), [](I n) { return n > 0; }))
            result.reason = "limit_price";
        cout << day << ',' << slot << ',' << stock << ',' << id << ',' << q.side;
        emit(cout, result, q.side);
        cout << std::endl;
    }
}
} // namespace

int main() {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    try {
        serve();
    } catch (const std::exception& e) {
        std::cerr << e.what() << std::endl;
        return 1;
    }
}
