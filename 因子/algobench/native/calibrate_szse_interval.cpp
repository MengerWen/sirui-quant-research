#include "../../../third_party/nlohmann-json/json.hpp"
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <memory>
#include <regex>
#include <stdexcept>
#include <string>
#include <vector>
#ifndef _WIN32
#include <sys/file.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <unistd.h>
#endif

using Json = nlohmann::json;
using Args = std::vector<std::string>;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;
namespace {
const char* usage = "calibrate_szse_interval [--resume] [--pair-native-build BUILD.json] [--fixed-v7-stage-root DIR] [--structural-native-build BUILD.json] [--f40-assignment-build BUILD.json] [--stock-pair-workers N] [--prepared-mysql CLIENT] REVISION RUN_ID SQL_LIMIT DATE [DATE ...]\n";
struct Interval {
    bool resume = false;
    std::string pair_build, fixed_root, structural_build, f40_assignment_build, stock_pair_workers, prepared_mysql, revision, id, sql_limit;
    Args dates;
};
Interval parse(const Args& argv) {
    Interval job;
    std::size_t i=0;
    while (i<argv.size() && argv[i].rfind("--",0)==0) {
        if (argv[i]=="--resume" && !job.resume) job.resume=true;
        else if (argv[i]=="--pair-native-build" && job.pair_build.empty() && i+1<argv.size())
            job.pair_build=fs::absolute(argv[++i]).string();
        else if (argv[i]=="--structural-native-build" && job.structural_build.empty() && i+1<argv.size())
            job.structural_build=fs::absolute(argv[++i]).string();
        else if (argv[i]=="--f40-assignment-build" && job.f40_assignment_build.empty() && i+1<argv.size())
            job.f40_assignment_build=fs::canonical(argv[++i]).string();
        else if (argv[i]=="--stock-pair-workers" && job.stock_pair_workers.empty() && i+1<argv.size()) {
            job.stock_pair_workers=argv[++i];
            if (!std::regex_match(job.stock_pair_workers,std::regex("([1-9]|1[0-6])")))
                throw std::invalid_argument(usage);
        }
        else if (argv[i]=="--fixed-v7-stage-root" && job.fixed_root.empty() && i+1<argv.size())
            job.fixed_root=fs::absolute(argv[++i]).string();
        else if (argv[i]=="--prepared-mysql" && job.prepared_mysql.empty() && i+1<argv.size())
            job.prepared_mysql=fs::canonical(argv[++i]).string();
        else throw std::invalid_argument(usage);
        ++i;
    }
    if (argv.size()-i<4 || argv.size()-i>8) throw std::invalid_argument(usage);
    job.revision=argv[i++]; job.id=argv[i++]; job.sql_limit=argv[i++];
    if (!std::regex_match(job.revision,std::regex("[a-f0-9]{40}")) ||
        !std::regex_match(job.id,std::regex("[a-z0-9][a-z0-9-]{0,70}")) ||
        !std::regex_match(job.sql_limit,std::regex("([1-9]|1[0-6])"))) throw std::invalid_argument(usage);
    job.dates.assign(argv.begin()+i,argv.end());
    if (!job.fixed_root.empty() && job.dates.size()!=1) throw std::invalid_argument(usage);
    for (const auto& day:job.dates)
        if (!std::regex_match(day,std::regex("[0-9]{4}-[0-9]{2}-[0-9]{2}"))) throw std::invalid_argument(usage);
    if (!std::is_sorted(job.dates.begin(),job.dates.end()) ||
        std::adjacent_find(job.dates.begin(),job.dates.end())!=job.dates.end()) throw std::invalid_argument(usage);
    return job;
}
#ifndef _WIN32
void run(const Args& args, FILE* output=nullptr) {
    std::vector<char*> pointers;
    for (const auto& arg:args) pointers.push_back(const_cast<char*>(arg.c_str()));
    pointers.push_back(nullptr);
    pid_t child=fork();
    if (child<0) throw std::runtime_error("cannot start "+args.front());
    if (!child) {
        if (output && dup2(fileno(output),STDOUT_FILENO)<0) _exit(126);
        execvp(pointers[0],pointers.data());
        _exit(127);
    }
    int status=0;
    while (waitpid(child,&status,0)<0) if (errno!=EINTR) throw std::runtime_error("waitpid failed");
    if (!WIFEXITED(status) || WEXITSTATUS(status)!=0)
        throw std::runtime_error(args.front()+" failed, child status "+std::to_string(status));
}

struct CloseFile {
    void operator()(FILE* handle) const noexcept { fclose(handle); }
};
using File = std::unique_ptr<FILE,CloseFile>;

std::string capture(const Args& args) {
    File file(tmpfile());
    if (!file) throw std::runtime_error("cannot open receipt staging file");
    run(args,file.get());
    if (fseek(file.get(),0,SEEK_END)) throw std::runtime_error("cannot locate receipt end");
    auto bytes=ftell(file.get());
    if (bytes<0 || bytes>32*1024*1024 || fseek(file.get(),0,SEEK_SET)) throw std::runtime_error("invalid receipt size");
    std::string result(static_cast<std::size_t>(bytes),'\0');
    if (fread(result.data(),1,result.size(),file.get())!=result.size()) throw std::runtime_error("short receipt read");
    return result;
}
std::string env(const char* key) {
    const auto value=std::getenv(key);
    if (!value || !*value) throw std::runtime_error(std::string("missing environment ")+key);
    return value;
}
void set(const char* name,const std::string& value) {
    if (setenv(name,value.c_str(),1)!=0) throw std::runtime_error(std::string("cannot set ")+name);
}
Json execute(const Interval& job) {
    constexpr const char* campaign="szse-cpp-calibration-20261122";
    const fs::path home=env("HOME"), persistent=env("SIRUI_OUTPUT_ROOT"), python=fs::path(env("SIRUI_VENV"))/"bin/python";
    if (getuid()!=1005 || home!="/home/wenjie" || persistent!=home/"hdd-store/outputs/sirui" ||
        capture({"git","rev-parse","HEAD"})!=job.revision+"\n") throw std::runtime_error("server account, result root or revision differs");
    const auto started=Clock::now();
    auto seconds=[&] { return std::chrono::duration<double>(Clock::now()-started).count(); };
    const fs::path control=home/".local/state/sirui"/campaign;
    const fs::path hot=fs::path("/tmp")/("wenjie-"+std::string(campaign))/(job.id+"-structural");
    const fs::path local=control/(job.id+"-interval"), out=persistent/campaign/(job.id+"-structural");
    const std::string key="quota/wenjie/outputs/sirui/"+std::string(campaign)+"/"+job.id;
    fs::create_directories(control);
    if (!job.resume && !fs::create_directory(local)) throw std::runtime_error("interval already exists");
    if (!fs::is_directory(local)) throw std::runtime_error("missing interval state");
    int lock=open((local/"run.lock").c_str(),O_CLOEXEC|O_CREAT|O_RDWR,0600);
    if (lock<0 || flock(lock,LOCK_EX|LOCK_NB)<0) throw std::runtime_error("interval is already running or unavailable");
    // The OS releases the process-owned lock on every exit, including a guard interruption.
    const auto dayfile=local/"dates.txt";
    std::string date_bytes;
    for (const auto& date:job.dates) date_bytes+=date+"\n";
    Json identity={{"revision",job.revision},{"id",job.id},{"dates",job.dates},{"sql_limit",job.sql_limit},{"pair_build",job.pair_build}};
    Args transport;
    if (!job.prepared_mysql.empty()) {
        const auto sha=capture({"sha256sum",job.prepared_mysql}).substr(0,64);
        if (!std::regex_match(sha,std::regex("[a-f0-9]{64}")))
            throw std::runtime_error("prepared Doris transport digest is invalid");
        identity["prepared_mysql"]={{"path",job.prepared_mysql},{"sha256",sha}};
        transport={"--prepared-mysql",job.prepared_mysql,"--prepared-mysql-sha256",sha};
    }
    if (!job.fixed_root.empty()) identity["fixed_v7_stage_root"]=job.fixed_root;
    if (!job.structural_build.empty()) identity["structural_native_build"]=job.structural_build;
    if (!job.f40_assignment_build.empty()) {
        const auto digest=capture({"sha256sum",job.f40_assignment_build}).substr(0,64);
        if (!std::regex_match(digest,std::regex("[a-f0-9]{64}")))
            throw std::runtime_error("F40 assignment build digest is invalid");
        identity["f40_assignment_build"]={{"path",job.f40_assignment_build},{"sha256",digest}};
    }
    if (!job.stock_pair_workers.empty()) identity["stock_pair_workers"]=std::stoi(job.stock_pair_workers);
    const auto identity_path=local/"identity.json";
    if (job.resume) {
        if (Json::parse(std::ifstream(identity_path))!=identity) throw std::runtime_error("resume identity differs");
        std::ifstream source(dayfile,std::ios::binary);
        if (std::string(std::istreambuf_iterator<char>(source),{})!=date_bytes) throw std::runtime_error("resume dates differ");
    } else {
        std::ofstream dates(dayfile,std::ios::binary); dates.exceptions(std::ios::badbit|std::ios::failbit);
        dates<<date_bytes; dates.close();
        std::ofstream saved(local/"identity.tmp"); saved.exceptions(std::ios::badbit|std::ios::failbit);
        saved<<identity.dump()<<"\n"; saved.close();fs::rename(local/"identity.tmp",identity_path);
    }
    const bool reuse_kernel=job.resume && fs::is_regular_file(control/(job.id+"-kernel")/"kernel-comparison.json");
    {
        Args collect={python.string(),"-SB","scripts/benchmark_factor_kernel_days.py","--expected-revision",job.revision,
            "--run-id",job.id+"-kernel","--expected-sql-limit",job.sql_limit,"--overlap-days","1","--dates"};
        collect.insert(collect.end(),job.dates.begin(),job.dates.end());
        if (job.resume) collect.push_back("--resume");
        if (!job.pair_build.empty()) collect.insert(collect.end(),{"--pair-native-build",job.pair_build});
        collect.insert(collect.end(),transport.begin(),transport.end());
        run(collect);
    }
    auto kernel=Json::parse(capture({"mc","cat",key+"-kernel/kernel-comparison.json"}));
    if (kernel.at("revision")!=job.revision || kernel.at("dates")!=job.dates || kernel.at("sql_limit")!=std::stoi(job.sql_limit))
        throw std::runtime_error("kernel completion identity differs");
    if (!transport.empty() && kernel.at("prepared_mysql")!=identity.at("prepared_mysql"))
        throw std::runtime_error("kernel Doris transport differs from its interval binding");
    const auto frozen=persistent/campaign/(job.id+"-kernel")/"BOUNDED_KERNEL_SCALE_BUNDLE.json";
    const auto& fit=kernel.at("frozen_kernel");
    if (fit.at("bundle_path")!=frozen.string()) throw std::runtime_error("kernel delivery path differs");
    const double kernel_end=seconds();
    fs::create_directories(hot/"tmp");fs::create_directories(hot/"slots");
    if (!job.stock_pair_workers.empty()) {
        set("SIRUI_STRUCTURAL_PAIR_WORKERS",job.stock_pair_workers);
        set("SIRUI_STRUCTURAL_LARGE_STOCK_OVERLAP_WORKERS",job.stock_pair_workers);
    }
    set("TMPDIR",(hot/"tmp").string());set("SIRUI_F40_TEMP_ROOT",(hot/"tmp").string());
    set("SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH","1");set("SIRUI_STRUCTURAL_CPU_SLOT_ROOT",(hot/"slots").string());
    set("SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY","16");set("SIRUI_STRUCTURAL_DAY_MEMORY_BUDGET_BYTES","34359738368");
    const std::string dates_hash=capture({"sha256sum",dayfile.string()}).substr(0,64);
    Args structural={python.string(),"-SB","scripts/run_open5m_selected_date_calibration.py","--config",
        "因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v7.yaml","--kernel-bundle",frozen.string(),
        "--bounded-kernel-sha256",fit.at("bundle_file_sha256").get<std::string>(),"--dates-file",dayfile.string(),
        "--expected-dates-sha256",dates_hash,"--expected-date-count",std::to_string(job.dates.size()),
        "--output-root",out.string(),"--scratch-root",(hot/"run").string(),"--expected-revision",job.revision,
        "--progress-path",(local/"structural-progress.json").string(),"--collection-day-concurrency","1",
        "--f40-workers","16","--f40-component-workers","1","--f40-day-concurrency","1","--mode","selected-date-calibration"};
    if (!job.fixed_root.empty()) structural.insert(structural.end(),{"--fixed-v7-stage-root",job.fixed_root});
    if (!job.structural_build.empty()) structural.insert(structural.end(),{"--structural-native-build",job.structural_build});
    if (!job.f40_assignment_build.empty()) structural.insert(structural.end(),{"--f40-assignment-build",job.f40_assignment_build});
    structural.insert(structural.end(),transport.begin(),transport.end());
    run(structural);
    auto delivery=Json::parse(capture({"mc","cat",key+"-structural/result.json"}));
    auto check=Json::parse(capture({"mc","cat",key+"-structural/bounded_parameter_conformance.json"}));
    if (delivery.at("passed")!=true || delivery.at("business_revision")!=job.revision ||
        delivery.at("runtime_parameters")!=(out/"BOUNDED_RUNTIME_PARAMETERS.json").string() ||
        check.at("passed")!=true || check.at("dates")!=job.dates)
        throw std::runtime_error("parameter delivery or durable readback differs");
    if (!transport.empty() || !job.f40_assignment_build.empty()) {
        const auto binding=Json::parse(capture({"mc","cat",key+"-structural/run_identity.json"}));
        if (!transport.empty() && binding.at("prepared_mysql")!=identity.at("prepared_mysql"))
            throw std::runtime_error("structural Doris transport differs from its interval binding");
        if (!job.f40_assignment_build.empty() && binding.at("f40_assignment_build_sha256")!=identity.at("f40_assignment_build").at("sha256"))
            throw std::runtime_error("structural F40 assignment differs from its interval binding");
    }
    const auto readback=local/"runtime-readback.json";
    {
        File copy(fopen(readback.c_str(),"wb"));
        if (!copy) throw std::runtime_error("cannot stage final parameter readback");
        run({"mc","cat",key+"-structural/BOUNDED_RUNTIME_PARAMETERS.json"},copy.get());
    }
    if (capture({"sha256sum",readback.string()}).substr(0,64)!=check.at("runtime_file_sha256").get<std::string>())
        throw std::runtime_error("final parameter bytes differ from conformance receipt");
    const double wall=seconds();
    Json result={{"revision",job.revision},{"dates",job.dates},{"resumed",job.resume},{"kernel_reused",reuse_kernel},
        {"fixed_v7_stage_root",job.fixed_root},{"kernel_delivery_seconds",kernel_end},{"wall_seconds",wall},{"seconds_per_day",wall/job.dates.size()},
        {"kernel_sha256",fit.at("bundle_file_sha256")},{"runtime_path",delivery.at("runtime_parameters")},
        {"runtime_sha256",check.at("runtime_file_sha256")}};
    if (!transport.empty()) result["prepared_mysql"]=identity.at("prepared_mysql");
    if (!job.f40_assignment_build.empty()) result["f40_assignment_build"]=identity.at("f40_assignment_build");
    return result;
}
#endif
}
int main(int argc,char** argv) {
    try {
        Args args(argv+1,argv+argc);
        if (args==Args{"--help"}) { std::cout<<usage; return 0; }
        const auto job=parse(args);
#ifndef _WIN32
        std::cout<<execute(job).dump()<<'\n';
        return 0;
#else
        (void)job;
        throw std::runtime_error("real interval calibration runs on the wenjie Linux compute account");
#endif
    } catch (const std::exception& e) { std::cerr<<e.what()<<'\n';return 1; }
}
