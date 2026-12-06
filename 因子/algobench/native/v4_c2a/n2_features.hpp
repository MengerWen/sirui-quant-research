#pragma once

#include "ensemble.hpp"

namespace stage1c::n2 {

struct FeatureSpec {
    std::string id;
    std::string family;
    Json registry;
    std::string missing_category;
    std::map<std::string, double> categories;
};

struct MatrixDay {
    Day day;
    std::vector<double> values;
};

using ValueMap = std::unordered_map<std::uint64_t, double>;

inline std::vector<FeatureSpec> signed_columns(const InputData& input, const std::vector<std::string>& ids) {
    const auto& spec = input.spec.at("n2");
    require(spec.at("original_columns") == input.base_cols && spec.at("cutoff") == cutoff &&
            spec.at("cutoff_training") == dev_end && spec.at("training_method") == "R1-a0-full_no_decay" &&
            spec.at("d24_input_hash") == "55e1018f523939f6838d537d520335d32e57bc9e636e5fa1997414248e6be93d",
            "N2 D24 base feature identity differs");
    const auto g2 = spec.at("groups").at("G2").get<std::vector<std::string>>();
    require(g2.size() == 34 && ids.size() >= g2.size() && std::equal(g2.begin(), g2.end(), ids.begin()),
            "The first 34 added features must be the complete signed G2 base");
    std::vector<FeatureSpec> columns;
    std::set<std::string> seen;
    for (const auto& id : ids) {
        auto row = spec.at("columns").at(id);
        require(row.at("variant_id") == id && row.at("scope") == "stock" && seen.insert(id).second,
                "Non-stock or duplicate tree feature: " + id);
        std::string absent;
        std::map<std::string, double> categories;
        if (row.at("type") == "categorical") {
            const auto& d = row.at("categorical");
            absent = d.at("missing");
            const auto values = d.at("values").get<std::vector<std::string>>();
            for (std::size_t i = 0; i < values.size(); ++i)
                if (values[i] != absent) categories.emplace(values[i], static_cast<double>(i));
        }
        columns.push_back({id, row.at("family_id"), std::move(row), std::move(absent), std::move(categories)});
    }
    return columns;
}

inline double feature_value(const arrow::Array& values, Row i, const FeatureSpec& feature) {
    if (values.IsNull(i)) return missing;
    if (feature.categories.empty()) return number(values, i);
    const auto text = string_at(values, i);
    if (text == feature.missing_category) return missing;
    const auto it = feature.categories.find(text);
    require(it != feature.categories.end(), "Category outside frozen dictionary for " + feature.id);
    return it->second;
}

inline std::vector<Json> source_objects(const Reader& source, const FeatureSpec& feature) {
    const auto& binding = feature.registry.at("source");
    auto objects = binding.at("objects").get<std::vector<Json>>();
    if (!objects.empty()) return objects;
    const auto& record = binding.at("manifest");
    const auto manifest = source.control(record.at("path"), record.at("sha256"));
    for (const auto& object : manifest.at("files")) {
        const auto path = fs::path(signed_path(object)).filename().string();
        if (path == "szse-2024.parquet" || path == "szse-2025.parquet" || path == "szse-2026.parquet")
            objects.push_back(object);
    }
    require(!objects.empty(), "No signed candidate parts for " + feature.id);
    return objects;
}

inline std::vector<ValueMap> candidate_values(const InputData& input, const std::vector<FeatureSpec>& columns,
                                               const std::string& first, const std::string& last, int workers,
                                               const std::set<std::string>& approved_dates) {
    require(!approved_dates.empty()&&*approved_dates.begin()==first&&*approved_dates.rbegin()==last&&last<=dev_end,
            "Only approved Development feature dates may be materialized");
    struct Shard {
        Json receipt;
        std::string owner;
        std::vector<std::size_t> indices;
    };
    std::map<std::string, Shard> grouped;
    for (std::size_t i = 0; i < columns.size(); ++i) {
        const auto& feature = columns[i];
        const std::string owner = feature.registry.at("source").at("owner");
        require(owner == "wenjie" || owner == "wangly" || owner == "task", "Unknown factor owner");
        for (const auto& receipt : source_objects(input.source, feature)) {
            const auto path = fs::path(signed_path(receipt)).filename().string();
            require(path.starts_with("szse-202") && path.size() == 17, "Unexpected source partition " + path);
            const auto year = path.substr(5, 4);
            if (year < first.substr(0, 4) || year > last.substr(0, 4)) continue;
            const auto key = receipt.at("sha256").get<std::string>();
            auto& shard = grouped.try_emplace(key, Shard{receipt, owner, {}}).first->second;
            require(signed_path(shard.receipt) == signed_path(receipt) && shard.owner == owner,
                    "Candidate source identity collision");
            shard.indices.push_back(i);
        }
    }
    const std::vector shards(grouped.begin(), grouped.end());
    std::vector<std::vector<ValueMap>> parts(shards.size());
    t2::parallel_work(shards.size(), std::min(workers, 6), [&](std::size_t j) {
        const auto& [digest, shard] = shards[j];
        auto file = [&] {
            if (shard.owner == "wenjie") return Reader::parquet(input.work_ / "in" / (digest + ".parquet"), shard.receipt);
            if (shard.owner == "task") {
                const auto path = fs::canonical(signed_path(shard.receipt));
                require(path.parent_path() == fs::canonical(input.work_ / "retention"), "Unapproved new-factor location");
                return Reader::parquet(path, shard.receipt);
            }
            return input.source.parquet(shard.receipt);
        }();
        std::shared_ptr<arrow::Schema> schema;
        check(file->GetSchema(&schema));
        std::vector<std::string> names{"date", "code"};
        std::vector<std::string> resolved;
        for (const auto i : shard.indices) {
            const auto& f = columns[i];
            auto name = f.registry.at("column").get<std::string>();
            if (schema->GetFieldIndex(name) == -1) name = f.id;
            require(schema->GetFieldIndex(name) != -1, "Signed object lacks stock feature " + f.id);
            resolved.push_back(name);
            if (std::find(names.begin(), names.end(), name) == names.end()) names.push_back(name);
        }
        // A signed annual container is verified in bytes, but only date keys
        // are inspected to identify needed row groups. No held-out feature
        // cell is accessed or materialized in the experiment's matrices.
        const int date_idx=schema->GetFieldIndex("date");
        std::vector<int> projection;
        for(const auto& name:names) projection.push_back(schema->GetFieldIndex(name));
        file->set_use_threads(false);
        std::unordered_set<std::uint64_t> seen;
        auto& result = parts[j];
        result.resize(resolved.size());
        int decoded_groups=0;
        for(int rg=0;rg<file->num_row_groups();++rg) {
            auto dates_only=project_group(*file,rg,{date_idx});
            const auto& dates=column(*dates_only,"date");
            std::vector<Row> selection;
            for(Row row=0;row<dates_only->num_rows();++row) {
                const auto d=date_at(dates,row);
                require(shard.owner!="task" || d<=dev_end,"Task-local annual source not Dev-filtered");
                if(approved_dates.contains(d)) selection.push_back(row);
            }
            if(selection.empty()) continue;
            ++decoded_groups;
            const auto table=project_group(*file,rg,projection);
            const auto& codes=column(*table,"code");
            for(const auto row:selection) {
                const auto day=date_at(dates,row);
                require(day<=dev_end&&approved_dates.contains(day),"Date outside W7 allowlist");
                const auto key=stock_day_key(day,stock_code(string_at(codes,row)));
                require(seen.insert(key).second,"Duplicate signed candidate stock-day");
                for(std::size_t col=0;col<resolved.size();++col) {
                    const auto v=feature_value(column(*table,resolved[col]),row,columns[shard.indices[col]]);
                    require(!std::isinf(v),"Infinite signed candidate");
                    if(std::isfinite(v)) result[col].emplace(key,v);
                }
            }
        }
        std::osyncstream(std::cout) << Json({{"stage", "candidate_shard"}, {"sha256", digest},
                                           {"stock_days", seen.size()}, {"columns", resolved.size()},
                                           {"row_groups_with_approved_dates",decoded_groups}}).dump() << '\n';
    });
    std::vector<ValueMap> result(columns.size());
    for (std::size_t j = 0; j < shards.size(); ++j) {
        for (std::size_t c = 0; c < parts[j].size(); ++c) {
            auto& part = parts[j][c];
            result[shards[j].second.indices[c]].merge(part);
            require(part.empty(), "Overlapping signed annual candidate stock-day");
        }
    }
    return result;
}

inline void put_added_columns(MatrixDay& matrix, const std::vector<FeatureSpec>& columns,
                              const std::vector<ValueMap>& values, std::size_t base_width) {
    const auto width = base_width + columns.size();
    const auto rows = matrix.day.stocks.size();
    std::vector<std::uint64_t> keys;
    for (const auto& stock : matrix.day.stocks) keys.push_back(stock_day_key(matrix.day.date, stock.code));
    for (std::size_t c = 0; c < columns.size(); ++c) {
        std::vector<std::size_t> positions;
        std::vector<double> observed;
        for (std::size_t i = 0; i < rows; ++i) {
            const auto it = values[c].find(keys[i]);
            if (it == values[c].end()) continue;
            positions.push_back(i);
            observed.push_back(it->second);
        }
        if (!observed.empty() && columns[c].registry.at("type") == "continuous")
            t2::r1_scale(observed, true);
        for (std::size_t i = 0; i < positions.size(); ++i)
            matrix.values[positions[i]*width + base_width + c] = observed[i];
    }
}

inline std::vector<MatrixDay> load_matrix_days(InputData& input, const std::vector<FeatureSpec>& columns,
                                             std::vector<Day> days, int workers) {
    require(!days.empty(), "No matrix trading sessions");
    std::set<std::string> approved_dates;
    for(const auto& day:days) approved_dates.insert(day.date);
    auto values = candidate_values(input, columns, days.front().date, days.back().date, workers, approved_dates);
    const auto width = input.base_cols.size() + columns.size();
    std::vector<MatrixDay> matrix(days.size());
    t2::parallel_work(days.size(), workers, [&](std::size_t j) {
        auto& item = matrix[j];
        item.day = std::move(days[j]);
        auto& day = item.day;
        std::sort(day.stocks.begin(), day.stocks.end(), [](const Stock& a, const Stock& b) {return a.code < b.code;});
        auto file = input.source.parquet(input.feature_days.at(day.date).at("artifacts").at("features"));
        auto names = input.base_cols;
        names.push_back("date");
        names.push_back("code");
        const auto table = project(*file, names);
        const auto& dates = column(*table, "date");
        const auto& codes = column(*table, "code");
        require(static_cast<std::size_t>(table->num_rows()) == day.stocks.size(), "Original 344 pool differs");
        for (Row row = 0; row < table->num_rows(); ++row)
            require(date_at(dates, row) == day.date && stock_code(string_at(codes, row)) == day.stocks[row].code,
                    "Original 344 rows have different ordered keys");
        item.values.resize(width * day.stocks.size(), missing);
        for (std::size_t c = 0; c < input.base_cols.size(); ++c) {
            const auto& field = column(*table, input.base_cols[c]);
            for (Row i = 0; i < table->num_rows(); ++i) {
                const auto v = number(field, i);
                require(!std::isinf(v), "Infinite value in original 344 features");
                item.values[i*width + c] = v;
            }
        }
        put_added_columns(item, columns, values, input.base_cols.size());
        if ((j+1) % 50 == 0 || j+1 == days.size())
            std::osyncstream(std::cout) << Json({{"stage", "matrix_day_loaded"}, {"date", day.date},
                                               {"slot", j + 1}, {"columns", width}}).dump() << std::endl;
    });
    return matrix;
}

inline std::vector<MatrixDay> load_matrix(InputData& input, const std::vector<FeatureSpec>& columns,
                                           const std::string& first, const std::string& last, int workers) {
    return load_matrix_days(input, columns,
        input.load(first, last, {}, false, workers, false, IndustryCutoff::PreviousSession), workers);
}

}  // namespace stage1c::n2
