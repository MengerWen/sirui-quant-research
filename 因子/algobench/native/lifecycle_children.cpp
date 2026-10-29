#include <cstdint>
#include <utility>

// https://docs.python.org/3.14/c-api/stable.html
extern "C" {
struct _object;
using PyObject = _object;
using PySize = std::intptr_t;
PyObject* PyDict_New();
int PyDict_SetItem(PyObject*, PyObject*, PyObject*);
PyObject* PyLong_FromLongLong(long long);
PyObject* PyList_GetItem(PyObject*, PySize);
int PyList_Append(PyObject*, PyObject*);
int PyObject_RichCompareBool(PyObject*, PyObject*, int);
void Py_DecRef(PyObject*);
}

namespace {
struct Owned {
    PyObject* value;
    explicit Owned(PyObject* object) : value(object) {}
    Owned(const Owned&) = delete;
    Owned& operator=(const Owned&) = delete;
    ~Owned() { if (value != nullptr) Py_DecRef(value); }
};

bool set(PyObject* dictionary, PyObject* key, PyObject* value) {
    return value != nullptr && PyDict_SetItem(dictionary,key,value) == 0;
}

PyObject* agreement(PyObject* vendor, bool determined, PyObject* side, PyObject* const* constants) {
    const int buy = PyObject_RichCompareBool(vendor,constants[6],2);
    const int sell = PyObject_RichCompareBool(vendor,constants[7],2);
    const int neutral = PyObject_RichCompareBool(vendor,constants[8],2);
    if (buy < 0 || sell < 0 || neutral < 0) return nullptr;
    if (!(buy || sell || neutral)) return constants[9];
    if (neutral) return constants[10];
    if (!determined) return constants[11];
    const int equal = PyObject_RichCompareBool(vendor,side,2);
    return equal < 0 ? nullptr : constants[equal ? 12 : 13];
}
}

extern "C" std::int64_t lifecycle_children_abi() { return 1; }

extern "C" int lifecycle_materialize_children(
    std::int64_t trade_count, std::int64_t cancel_count, const void* const* buffers,
    PyObject* const* timestamps, PyObject* const* sides,
    PyObject* const* vendor_trade, PyObject* const* vendor_cancel,
    PyObject* const* reasons, PyObject* const* keys, PyObject* const* constants,
    PyObject* trades, PyObject* cancels) {
    const auto* target = static_cast<const std::int64_t*>(buffers[0]);
    const auto* trade_positions = static_cast<const std::int64_t*>(buffers[1]);
    const auto* cancel_positions = static_cast<const std::int64_t*>(buffers[2]);
    const auto* bid = static_cast<const std::int64_t*>(buffers[3]);
    const auto* ask = static_cast<const std::int64_t*>(buffers[4]);
    const auto* owner = static_cast<const std::int64_t*>(buffers[5]);
    const auto* aggressors = static_cast<const std::int64_t*>(buffers[6]);
    const auto* seq = static_cast<const std::int64_t*>(buffers[7]);
    const auto* quantities = static_cast<const std::int64_t*>(buffers[8]);
    const auto* prices = static_cast<const std::int64_t*>(buffers[9]);
    const auto* ids = static_cast<const std::int64_t*>(buffers[10]);
    const auto* before = static_cast<const std::int64_t*>(buffers[11]);
    const auto* after = static_cast<const std::int64_t*>(buffers[12]);
    const auto* reason_codes = static_cast<const std::int8_t*>(buffers[13]);
    for (std::int64_t row = 0; row < trade_count; ++row) {
        const auto position = trade_positions[row], left = bid[position], right = ask[position];
        if (target[left] < 0 && target[right] < 0) continue;
        const auto candidate = aggressors[position];
        const bool determined = candidate >= 0;
        Owned sequence(PyLong_FromLongLong(seq[position]));
        Owned quantity(PyLong_FromLongLong(quantities[position]));
        Owned price(PyLong_FromLongLong(prices[position]));
        Owned aggressor_id(determined ? PyLong_FromLongLong(ids[candidate]) : nullptr);
        if (!sequence.value || !quantity.value || !price.value || (determined && !aggressor_id.value)) return 1;
        auto* side = determined ? sides[candidate] : constants[3];
        auto* vendor = vendor_trade[row];
        auto* agrees = agreement(vendor,determined,side,constants);
        if (agrees == nullptr) return 1;
        for (std::int64_t role = 0; role < 2; ++role) {
            const auto index = role == 0 ? left : right, other = role == 0 ? right : left;
            if (target[index] < 0) continue;
            Owned dictionary(PyDict_New());
            Owned counterparty(PyLong_FromLongLong(ids[other]));
            Owned remaining_before(PyLong_FromLongLong(before[position*2+role]));
            Owned remaining_after(PyLong_FromLongLong(after[position*2+role]));
            if (!dictionary.value || !counterparty.value || !remaining_before.value || !remaining_after.value) return 1;
            PyObject* values[] = {sequence.value,timestamps[position],quantity.value,price.value,
                constants[role == 0 ? 4 : 5],counterparty.value,remaining_before.value,remaining_after.value,
                constants[determined ? 1 : 2],determined ? aggressor_id.value : constants[0],side,
                reasons[reason_codes[position]],vendor,agrees};
            for (std::int64_t column = 0; column < 14; ++column)
                if (!set(dictionary.value,keys[column],values[column])) return 1;
            auto* output = PyList_GetItem(trades,target[index]);
            if (output == nullptr || PyList_Append(output,dictionary.value) != 0) return 1;
        }
    }
    for (std::int64_t row = 0; row < cancel_count; ++row) {
        const auto position = cancel_positions[row], index = target[owner[position]];
        if (index < 0) continue;
        Owned dictionary(PyDict_New());
        Owned sequence(PyLong_FromLongLong(seq[position]));
        Owned quantity(PyLong_FromLongLong(quantities[position]));
        Owned remaining_before(PyLong_FromLongLong(before[position*2]));
        Owned remaining_after(PyLong_FromLongLong(after[position*2]));
        if (!dictionary.value || !sequence.value || !quantity.value || !remaining_before.value || !remaining_after.value) return 1;
        const std::int64_t columns[] = {0,1,2,6,7,14};
        PyObject* values[] = {sequence.value,timestamps[position],quantity.value,
            remaining_before.value,remaining_after.value,vendor_cancel[row]};
        for (std::int64_t column = 0; column < 6; ++column)
            if (!set(dictionary.value,keys[columns[column]],values[column])) return 1;
        auto* output = PyList_GetItem(cancels,index);
        if (output == nullptr || PyList_Append(output,dictionary.value) != 0) return 1;
    }
    return 0;
}
