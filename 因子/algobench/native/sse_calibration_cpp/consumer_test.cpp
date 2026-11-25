#include "../object_publication/internal.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>
#include <iostream>

namespace {

template<class T>
T checked(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

std::shared_ptr<arrow::RecordBatch> read_batch(std::shared_ptr<arrow::io::InputStream> input) {
    auto reader = checked(arrow::ipc::RecordBatchStreamReader::Open(std::move(input)));
    auto batch = checked(reader->Next());
    if (!batch || checked(reader->Next())) throw std::runtime_error("expected exactly one Arrow batch");
    return batch;
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 3) throw std::invalid_argument("expected IPC path and runtime SHA-256");
        const auto packet = read_batch(checked(arrow::io::ReadableFile::Open(argv[1])));
        const auto& names = static_cast<const arrow::StringArray&>(*packet->column(0));
        const auto& payloads = static_cast<const arrow::LargeBinaryArray&>(*packet->column(1));
        const auto section = [&](std::string_view name) {
            for (std::int64_t i = 0; i < packet->num_rows(); ++i)
                if (names.GetView(i) == name)
                    return read_batch(std::make_shared<arrow::io::BufferReader>(
                        std::make_shared<arrow::Buffer>(payloads.GetView(i))));
            throw std::runtime_error("missing factor output section: " + std::string(name));
        };
        const auto factors = section("factors");
        if (factors->num_rows() != 1 || factors->num_columns() != 340)
            throw std::runtime_error("factor consumer must return one row with 340 columns");
        sirui::publication::detail::StreamHash digest;
        for (int i = 0; i < factors->num_columns(); ++i) {
            const auto& column = *factors->column(i);
            if (column.type_id() != arrow::Type::DOUBLE || column.IsNull(0))
                throw std::runtime_error("factor column must carry a binary64 value");
            const auto& name = factors->schema()->field(i)->name();
            const auto value = static_cast<const arrow::DoubleArray&>(column).Value(0);
            digest.add(std::string_view(name.c_str(), name.size() + 1));
            digest.add({reinterpret_cast<const char*>(&value), sizeof(value)});
        }
        const auto audit = section("audits");
        const auto runtime = audit->GetColumnByName("runtime_sha256");
        if (!runtime || static_cast<const arrow::StringArray&>(*runtime).GetView(0) != argv[2])
            throw std::runtime_error("factor consumer read a different runtime package");
        std::cout << "340 factor columns, binary64 SHA-256 " << digest.finish().sha256 << '\n';
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
