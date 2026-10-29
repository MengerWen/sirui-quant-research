#include <cstdint>
#include <new>
#include <unordered_set>
#include <vector>

extern "C" {
struct _object;
using PyObject = _object;
using PySize = std::intptr_t;
PyObject* PyTuple_New(PySize);
int PyTuple_SetItem(PyObject*, PySize, PyObject*);
PyObject* PyLong_FromLongLong(long long);
void Py_DecRef(PyObject*);
}

extern "C" std::int64_t event_identity_abi() { return 1; }

extern "C" int event_group_order_ids(std::int64_t count, const std::int64_t* ids,
    const std::int64_t* starts, const std::int64_t* stops, PyObject** output) {
    try {
        std::vector<std::int64_t> unique;
        std::unordered_set<std::int64_t> seen;
        for (std::int64_t group=0;group<count;++group) {
            unique.clear();
            seen.clear();
            for (auto position=starts[group];position<stops[group];++position)
                if (seen.insert(ids[position]).second) unique.push_back(ids[position]);
            auto* tuple=PyTuple_New(static_cast<PySize>(unique.size()));
            if (!tuple) return 1;
            for (std::size_t column=0;column<unique.size();++column) {
                auto* number=PyLong_FromLongLong(unique[column]);
                if (!number || PyTuple_SetItem(tuple,static_cast<PySize>(column),number)!=0) {
                    Py_DecRef(tuple);
                    return 1;
                }
            }
            Py_DecRef(output[group]);
            output[group]=tuple;
        }
    } catch (const std::bad_alloc&) { return 1; }
    return 0;
}
