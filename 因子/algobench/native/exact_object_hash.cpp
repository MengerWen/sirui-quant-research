#include <algorithm>
#include <bit>
#include <charconv>
#include <cstdint>
#include <cstring>
#include <new>
#include <string>
#include <vector>

// 只声明 CPython Stable ABI 的不透明对象接口，不读取解释器对象布局。
// https://docs.python.org/3.14/c-api/stable.html
extern "C" {
struct _object;
using PyObject = _object;
using PySize = std::intptr_t;
PyObject* PyObject_Type(PyObject*);
PyObject* PyObject_GetAttrString(PyObject*, const char*);
int PyObject_IsInstance(PyObject*, PyObject*);
int PyObject_IsTrue(PyObject*);
PyObject* PyErr_Occurred();
void Py_DecRef(PyObject*);
long long PyLong_AsLongLongAndOverflow(PyObject*, int*);
double PyFloat_AsDouble(PyObject*);
const char* PyUnicode_AsUTF8AndSize(PyObject*, PySize*);
PySize PyList_Size(PyObject*);
PyObject* PyList_GetItem(PyObject*, PySize);
PySize PyTuple_Size(PyObject*);
PyObject* PyTuple_GetItem(PyObject*, PySize);
int PyDict_Next(PyObject*, PySize*, PyObject**, PyObject**);
void PyErr_Clear();
}

namespace {
using U64 = std::uint64_t;
constexpr std::size_t maximum_token_bytes = 1024 * 1024;

void round(U64& a, U64& b, U64& c, U64& d) {
    a += b; b = std::rotl(b, 13) ^ a; a = std::rotl(a, 32);
    c += d; d = std::rotl(d, 16) ^ c;
    a += d; d = std::rotl(d, 21) ^ a;
    c += b; b = std::rotl(b, 17) ^ c; c = std::rotl(c, 32);
}

U64 hash_bytes(const std::string& text) {
    const U64 key0 = 0x3736353433323130ULL, key1 = 0x3635343332313938ULL;
    U64 a = 0x736f6d6570736575ULL ^ key0, b = 0x646f72616e646f6dULL ^ key1;
    U64 c = 0x6c7967656e657261ULL ^ key0, d = 0x7465646279746573ULL ^ key1;
    const auto* bytes = reinterpret_cast<const unsigned char*>(text.data());
    const auto stop = text.size() - text.size() % 8;
    for (std::size_t start = 0; start < stop; start += 8) {
        U64 word = 0;
        for (unsigned index = 0; index < 8; ++index) word |= U64{bytes[start + index]} << (index * 8);
        d ^= word; round(a,b,c,d); round(a,b,c,d); a ^= word;
    }
    U64 word = static_cast<U64>(text.size()) << 56;
    for (std::size_t index = 0; index < text.size() - stop; ++index)
        word |= U64{bytes[stop + index]} << (index * 8);
    d ^= word; round(a,b,c,d); round(a,b,c,d); a ^= word; c ^= 255;
    for (int index = 0; index < 4; ++index) round(a,b,c,d);
    U64 value = a ^ b ^ c ^ d;
    value ^= value >> 30; value *= 0xbf58476d1ce4e5b9ULL;
    value ^= value >> 27; value *= 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

void integer(std::string& out, std::int64_t value) {
    char buffer[32];
    const auto converted = std::to_chars(buffer, buffer + sizeof(buffer), value);
    out.append(buffer, converted.ptr);
}

void float_hex(std::string& out, double value) {
    const U64 bits = std::bit_cast<U64>(value);
    const auto exponent = static_cast<int>((bits >> 52) & 2047);
    const auto fraction = bits & 0xfffffffffffffULL;
    if (exponent == 2047 && fraction) { out += "nan"; return; }
    if (bits >> 63) out += '-';
    if (exponent == 2047) { out += "inf"; return; }
    if (exponent == 0 && fraction == 0) { out += "0x0.0p+0"; return; }
    out += exponent == 0 ? "0x0." : "0x1.";
    for (int index = 0; index < 13; ++index) out += "0123456789abcdef"[(fraction >> (48-index*4)) & 15];
    out += 'p';
    const auto power = exponent == 0 ? -1022 : exponent - 1023;
    if (power >= 0) out += '+';
    integer(out, power);
}

void quoted(std::string& out, const char* bytes, std::size_t size) {
    out += '"';
    for (std::size_t index = 0; index < size; ++index) {
        const auto value = static_cast<unsigned char>(bytes[index]);
        switch (value) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (value < 32) {
                    out += "\\u00";
                    out += "0123456789abcdef"[value >> 4];
                    out += "0123456789abcdef"[value & 15];
                } else out += static_cast<char>(value);
        }
    }
    out += '"';
}

PyObject* exact_type(PyObject* value) {
    auto* type = PyObject_Type(value);
    if (type != nullptr) Py_DecRef(type);
    return type;
}

bool text(PyObject* value, const char*& bytes, PySize& size) {
    bytes = PyUnicode_AsUTF8AndSize(value, &size);
    if (bytes == nullptr) { PyErr_Clear(); return false; }
    return size >= 0 && static_cast<std::size_t>(size) <= maximum_token_bytes;
}

bool integer_cell(std::string& out, PyObject* value) {
    int overflow = 0;
    const auto number = PyLong_AsLongLongAndOverflow(value, &overflow);
    if (overflow || PyErr_Occurred()) { PyErr_Clear(); return false; }
    out += "{\"kind\":\"int\",\"value\":"; integer(out, number); out += '}';
    return true;
}

bool canonical(std::string& out, PyObject* value, PyObject* const* types,
        PyObject* none, PyObject* missing, PyObject* truth, unsigned depth) {
    if (depth > 64 || out.size() > maximum_token_bytes) return false;
    if (value == none || value == missing) { out += "{\"kind\":\"null\"}"; return true; }
    const auto* type = exact_type(value);
    if (type == types[0]) {
        return integer_cell(out, value);
    } else if (type == types[1]) {
        out += "{\"kind\":\"float\",\"value\":\"";
        float_hex(out, PyFloat_AsDouble(value)); out += "\"}";
    } else if (type == types[2]) {
        const char* bytes = nullptr; PySize size = 0;
        if (!text(value, bytes, size)) return false;
        out += "{\"kind\":\"str\",\"value\":";
        quoted(out, bytes, static_cast<std::size_t>(size)); out += '}';
    } else if (type == types[3]) {
        out += value == truth ? "{\"kind\":\"bool\",\"value\":true}" : "{\"kind\":\"bool\",\"value\":false}";
    } else if (type == types[4] || type == types[5]) {
        const bool list = type == types[4];
        const auto count = list ? PyList_Size(value) : PyTuple_Size(value);
        out += "{\"kind\":\"sequence\",\"value\":[";
        for (PySize index = 0; index < count; ++index) {
            if (index) out += ',';
            auto* item = list ? PyList_GetItem(value, index) : PyTuple_GetItem(value, index);
            if (!canonical(out,item,types,none,missing,truth,depth+1)) return false;
        }
        out += "]}";
    } else if (type == types[6]) {
        struct Item { std::string key; PyObject* value; };
        std::vector<Item> items;
        PySize position = 0; PyObject *key = nullptr, *item = nullptr;
        while (PyDict_Next(value, &position, &key, &item)) {
            const char* bytes = nullptr; PySize size = 0;
            if (exact_type(key) != types[2] || !text(key,bytes,size)) return false;
            items.push_back({std::string(bytes,static_cast<std::size_t>(size)),item});
        }
        std::sort(items.begin(),items.end(),[](const Item& left,const Item& right){return left.key < right.key;});
        out += "{\"kind\":\"mapping\",\"value\":{";
        bool first = true;
        for (const auto& entry : items) {
            if (!first) out += ',';
            first = false;
            quoted(out,entry.key.data(),entry.key.size()); out += ':';
            if (!canonical(out,entry.value,types,none,missing,truth,depth+1)) return false;
        }
        out += "}}";
    } else if (type == types[7]) {
        auto* nanoseconds = PyObject_GetAttrString(value, "value");
        if (nanoseconds == nullptr) { PyErr_Clear(); return false; }
        int overflow = 0;
        const auto number = PyLong_AsLongLongAndOverflow(nanoseconds, &overflow);
        Py_DecRef(nanoseconds);
        if (overflow || PyErr_Occurred()) { PyErr_Clear(); return false; }
        out += "{\"kind\":\"timestamp\",\"value\":"; integer(out,number); out += '}';
    } else if (type == types[8]) {
        out += PyObject_IsTrue(value) ? "{\"kind\":\"bool\",\"value\":true}" : "{\"kind\":\"bool\",\"value\":false}";
    } else if (PyObject_IsInstance(value,types[9]) == 1) {
        return integer_cell(out,value);
    } else if (PyObject_IsInstance(value,types[10]) == 1) {
        const double number = PyFloat_AsDouble(value);
        if (PyErr_Occurred()) { PyErr_Clear(); return false; }
        out += "{\"kind\":\"float\",\"value\":\""; float_hex(out,number); out += "\"}";
    } else {
        PyErr_Clear();
        return false;
    }
    return out.size() <= maximum_token_bytes;
}
}

extern "C" std::int64_t exact_object_hash_abi() { return 1; }

extern "C" int exact_object_hashes(std::int64_t rows, PyObject* const* objects,
        PyObject* const* types, PyObject* none, PyObject* missing, PyObject* truth,
        std::uint64_t* hashes, std::uint8_t* supported) {
    try {
        std::string token;
        token.reserve(256);
        for (std::int64_t row = 0; row < rows; ++row) {
            token.clear();
            const bool valid = canonical(token,objects[row],types,none,missing,truth,0);
            supported[row] = valid;
            hashes[row] = valid ? hash_bytes(token) : 0;
        }
        return 0;
    } catch (const std::bad_alloc&) { return 2; }
}
