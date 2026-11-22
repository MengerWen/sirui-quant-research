#include "../../../third_party/nlohmann-json/json.hpp"
#include <arrow/api.h>
#include <arrow/util/thread_pool.h>
#include <parquet/arrow/writer.h>
#include <cmath>
#include <iostream>
#include <map>
#include <set>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

using Json = nlohmann::json;
#include "kernel_fit_parquet.hpp"

#define TEXT_INNER(x) #x
#define TEXT(x) TEXT_INNER(x)

namespace {
using kernel_parquet::checked;
using Array = std::shared_ptr<arrow::Array>;
struct Unsupported : std::runtime_error { using std::runtime_error::runtime_error; };

void require(bool valid, const char* message) {
    if (!valid) throw std::invalid_argument(message);
}
void success(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}
std::shared_ptr<arrow::Table> read_source(const Json& spec) {
    auto handle = checked(arrow::io::ReadableFile::Open(spec.at("path").get<std::string>()));
    auto size = checked(handle->GetSize());
    if (size > 64 * 1024 * 1024) throw Unsupported("source panel exceeds the native 64 MiB staging limit");
    require(size > 0, "empty source panel file");
    auto bytes = checked(handle->ReadAt(0, size));
    require(bytes->size() == size && kernel_parquet::sha256(*bytes) == spec.at("sha256").get<std::string>(), "source panel checksum differs");
    auto reader = checked(parquet::arrow::OpenFile(std::make_shared<arrow::io::BufferReader>(bytes),
                                                   arrow::default_memory_pool()));
    reader->set_use_threads(true);
    return checked(checked(reader->ReadTable())->CombineChunks());
}

std::string_view key(const arrow::Array& array, int64_t row) {
    require(!array.IsNull(row), "missing stock-day key");
    if (array.type_id() == arrow::Type::STRING) return static_cast<const arrow::StringArray&>(array).GetView(row);
    if (array.type_id() == arrow::Type::LARGE_STRING) return static_cast<const arrow::LargeStringArray&>(array).GetView(row);
    throw Unsupported("stock-day key requires legacy conversion");
}

Array normalized_factor(const Array& input, const std::vector<bool>& gaps) {
    if (input->type_id() != arrow::Type::DOUBLE) throw Unsupported("factor dtype requires legacy conversion");
    const auto& a = static_cast<const arrow::DoubleArray&>(*input);
    bool has_nan = false;
    for (int64_t row = 0; row < a.length(); ++row) {
        if (a.IsNull(row)) continue;
        const double value = a.Value(row);
        require(!std::isinf(value), "infinite factor value");
        require(!gaps[row] || std::isnan(value), "registered source-gap factor must be missing");
        has_nan |= std::isnan(value);
    }
    if (!has_nan) return input;
    arrow::DoubleBuilder builder;
    success(builder.Reserve(a.length()));
    for (int64_t row = 0; row < a.length(); ++row) {
        if (a.IsNull(row) || std::isnan(a.Value(row))) builder.UnsafeAppendNull();
        else builder.UnsafeAppend(a.Value(row));
    }
    return checked(builder.Finish());
}

void merge(const Json& spec) {
    success(arrow::SetCpuThreadPoolCapacity(4));
    const auto day = spec.at("date").get<std::string>();
    const auto codes = spec.at("codes").get<std::vector<std::string>>();
    const auto gaps = spec.at("gap_codes").get<std::set<std::string>>();
    const std::set<std::string> members(codes.begin(),codes.end());
    if (codes.empty()) throw Unsupported("empty pool requires its legacy output dtypes");
    require(members.size() == codes.size(), "stock keys must be unique");
    std::vector<bool> gap_rows;
    for (const auto& code : codes) gap_rows.push_back(gaps.count(code) != 0);
    for (const auto& code : gaps) require(members.count(code) == 1, "registered gap outside the stock pool");
    const auto order = spec.at("model_columns").get<std::vector<std::string>>();
    const auto& sources = spec.at("sources");
    require(sources.is_object() && sources.size() == 4, "four accepted factor sources required");
    struct Column { std::shared_ptr<arrow::Field> field; Array data; Json metadata; };
    std::map<std::string,Column> by_name;
    Json pandas;
    for (auto source : {"old","depth","cancel_buy","cancel_sell"}) {
        const auto& description = sources.at(source);
        const auto& fields = description.at("features");
        auto table = read_source(description);
        require(table->num_rows() == static_cast<int64_t>(codes.size()) &&
                table->num_columns() == static_cast<int>(fields.size()) + 2, "source panel coverage differs");
        auto schema = table->schema();
        auto metadata = schema->metadata();
        if (!metadata || !metadata->Contains("pandas")) throw Unsupported("source has no pandas dtype metadata");
        auto info = Json::parse(checked(metadata->Get("pandas")));
        if (!info.at("index_columns").empty()) throw Unsupported("source has a stored index");
        const auto& attrs = info.at("columns");
        require(attrs.size() == static_cast<size_t>(table->num_columns()), "field metadata count differs");
        if (pandas.is_null()) { pandas = info; pandas["columns"] = Json::array(); }
        for (int c=0; c<table->num_columns(); ++c) {
            const std::string original = c<2 ? (c==0 ? "date" : "code") : fields.at(c-2).at("original_column").get<std::string>();
            const auto name = c<2 ? original : fields.at(c-2).at("model_column").get<std::string>();
            auto field = schema->field(c);
            require(field->name() == original && attrs[c].at("field_name") == original, "source factor column order differs");
            auto values = table->column(c)->chunk(0);
            if (c<2) {
                for (int64_t i=0; i<table->num_rows(); ++i)
                    require(key(*values,i) == (c==0 ? day : codes[i]), "source stock-day order differs");
                if (by_name.count(name)) continue;
            } else { values = normalized_factor(values,gap_rows); }
            auto attr = attrs[c];
            attr["name"] = name; attr["field_name"] = name;
            require(by_name.emplace(name,Column{field->WithName(name),values,attr}).second, "duplicate model column");
        }
    }
    std::vector<std::shared_ptr<arrow::Field>> fields;
    std::vector<Array> arrays;
    auto names = std::vector<std::string>{"date","code"};
    names.insert(names.end(), order.begin(), order.end());
    for (const auto& name : names) {
        auto found = by_name.find(name);
        require(found != by_name.end(), "missing or duplicate column in frozen model order");
        fields.push_back(found->second.field); arrays.push_back(found->second.data);
        pandas["columns"].push_back(found->second.metadata);
        by_name.erase(found);
    }
    require(by_name.empty(), "unconsumed source panel columns");
    auto schema = arrow::schema(std::move(fields),arrow::key_value_metadata({"pandas"},{pandas.dump()}));
    auto result = arrow::Table::Make(schema,arrays);
    auto out = checked(arrow::io::BufferOutputStream::Create());
    auto properties = parquet::WriterProperties::Builder().compression(parquet::Compression::SNAPPY)->build();
    auto arrow_properties = parquet::ArrowWriterProperties::Builder().store_schema()->set_use_threads(true)->build();
    success(parquet::arrow::WriteTable(*result,arrow::default_memory_pool(),out,1024*1024,properties,arrow_properties));
    auto data = checked(out->Finish());
#ifdef _WIN32
    if (_setmode(_fileno(stdout),_O_BINARY) < 0) throw std::runtime_error("cannot select binary stdout");
#endif
    std::cout.write(reinterpret_cast<const char*>(data->data()),data->size());
    std::cout.flush();
    if (!std::cout) throw std::runtime_error("incomplete Parquet output");
}
}
int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string(argv[1]) == "--identity") {
            std::cout << Json{{"abi",1},{"source_sha256",TEXT(MERGE_SOURCE_HASH)},{"parquet_header_sha256",TEXT(MERGE_PARQUET_HASH)},
                {"json_header_sha256",TEXT(MERGE_JSON_HASH)},{"arrow_version",arrow::GetBuildInfo().version_string}}.dump() << '\n';
        } else {
            require(argc == 1, "pass the signed panel manifest on stdin");
            merge(Json::parse(std::cin));
        }
        return 0;
    } catch(const Unsupported& error) { std::cerr << error.what() << '\n'; return 3; }
      catch(const std::exception& error) { std::cerr << error.what() << '\n'; return 1; }
}
