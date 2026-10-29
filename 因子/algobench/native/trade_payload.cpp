#include <cmath>
#include <cstdint>
#include <limits>

extern "C" {
struct _object;
using PyObject = _object;
using PySize = std::intptr_t;
PyObject* PyObject_Type(PyObject*);
PyObject* PyObject_GetAttr(PyObject*, PyObject*);
PyObject* PyDict_GetItem(PyObject*, PyObject*);
PySize PyList_Size(PyObject*);
PyObject* PyList_GetItem(PyObject*, PySize);
long long PyLong_AsLongLongAndOverflow(PyObject*, int*);
void Py_DecRef(PyObject*);
void PyErr_Clear();
PyObject* PyErr_Occurred();
}

namespace {
bool exact_type(PyObject* value, PyObject* type) {
    if (!value) return false;
    auto* actual = PyObject_Type(value);
    if (!actual) return false;
    const bool equal = actual == type;
    Py_DecRef(actual);
    return equal;
}

bool integer(PyObject* value, PyObject* type, std::int64_t& result) {
    if (!exact_type(value,type)) return false;
    int overflow = 0;
    result = PyLong_AsLongLongAndOverflow(value,&overflow);
    if (overflow || PyErr_Occurred()) { PyErr_Clear(); return false; }
    return true;
}

bool timestamp(PyObject* value, PyObject* const* types, PyObject* const* keys,
               PyObject* none, std::int64_t& result) {
    if (!exact_type(value,types[3])) return false;
    auto* timezone = PyObject_GetAttr(value,keys[6]);
    if (!timezone) { PyErr_Clear(); return false; }
    const bool naive = timezone == none;
    Py_DecRef(timezone);
    if (!naive) return false;
    auto* number = PyObject_GetAttr(value,keys[5]);
    if (!number) { PyErr_Clear(); return false; }
    const bool valid = integer(number,types[0],result);
    Py_DecRef(number);
    return valid;
}
constexpr std::int64_t exact_limit = INT64_C(9007199254740992);
}

extern "C" std::int64_t trade_payload_abi() { return 1; }

extern "C" int trade_execution_arrays(std::int64_t count, PyObject* const* events,
    PyObject* const* types, PyObject* const* keys, PyObject* none,
    double* quantities, std::int64_t* times, double* sequences) {
    for (std::int64_t row=0;row<count;++row) {
        auto* event=events[row];
        if (!exact_type(event,types[2])) return 1;
        std::int64_t qty=0,sequence=0;
        if (!integer(PyDict_GetItem(event,keys[0]),types[0],qty)
            || !integer(PyDict_GetItem(event,keys[1]),types[0],sequence)
            || !timestamp(PyDict_GetItem(event,keys[2]),types,keys,none,times[row])) return 1;
        quantities[row]=static_cast<double>(qty);
        sequences[row]=static_cast<double>(sequence);
    }
    return 0;
}

extern "C" int trade_aggressive_summaries(std::int64_t count, const std::int64_t* ids,
    PyObject* const* lists, PyObject* const* types, PyObject* const* keys,
    PyObject* none, PyObject* yes, PyObject* no,
    double* quantities, std::int64_t* first, std::int64_t* last) {
    for (std::int64_t row=0;row<count;++row) {
        if (ids[row] < -exact_limit || ids[row] > exact_limit || !exact_type(lists[row],types[1])) return 1;
        const auto size=PyList_Size(lists[row]);
        if (size < 0) { PyErr_Clear(); return 1; }
        first[row]=last[row]=-1;
        quantities[row]=0;
        std::int64_t first_seq=0,last_seq=0,first_time=0,last_time=0,total=0;
        for (PySize position=0;position<size;++position) {
            auto* event=PyList_GetItem(lists[row],position);
            if (!exact_type(event,types[2])) return 1;
            auto* determined=PyDict_GetItem(event,keys[3]);
            if (!determined || determined==none || determined==no) continue;
            if (determined!=yes) return 1;
            std::int64_t owner=0,qty=0,sequence=0,time=0;
            auto* owner_value=PyDict_GetItem(event,keys[4]);
            if (!owner_value || owner_value==none) continue;
            if (!integer(owner_value,types[0],owner) || owner < -exact_limit || owner > exact_limit) return 1;
            if (owner!=ids[row]) continue;
            auto* qty_value=PyDict_GetItem(event,keys[0]);
            if (!qty_value || qty_value==none) continue;
            if (!integer(qty_value,types[0],qty) || qty>exact_limit) return 1;
            if (qty<0) continue;
            if (!integer(PyDict_GetItem(event,keys[1]),types[0],sequence)
                || sequence < -exact_limit || sequence > exact_limit
                || !timestamp(PyDict_GetItem(event,keys[2]),types,keys,none,time)) return 1;
            if (qty > exact_limit-total) return 1;
            total+=qty;
            if (first[row]<0 || sequence<first_seq || (sequence==first_seq && time<first_time)) {
                first[row]=position;first_seq=sequence;first_time=time;
            }
            if (last[row]<0 || sequence>last_seq || (sequence==last_seq && time>=last_time)) {
                last[row]=position;last_seq=sequence;last_time=time;
            }
        }
        quantities[row]=static_cast<double>(total);
    }
    return 0;
}
