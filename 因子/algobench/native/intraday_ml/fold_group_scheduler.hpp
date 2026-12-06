#pragma once
#include <algorithm>
#include <condition_variable>
#include <deque>
#include <exception>
#include <functional>
#include <future>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

namespace c1 {
// Bounded shared pool for independent LightGBM bin groups. A group owns its
// dataset and executes members serially (no shared mutable Booster/Dataset).
// Fold controllers wait outside this pool, so waiting does not consume a CPU slot.
class FoldGroupScheduler {
public:
    explicit FoldGroupScheduler(int workers) {
        if(workers<1||workers>16)throw std::invalid_argument("CPU budget must be 1..16");
        try {
            for(int i=0;i<workers;++i)threads_.emplace_back([this]{
                for(;;){
                    std::function<void()> task;
                    {
                        std::unique_lock<std::mutex> lock(mutex_);
                        ready_.wait(lock,[&]{return closing_||!queue_.empty();});
                        if(queue_.empty())return;
                        task=std::move(queue_.front());queue_.pop_front();
                    }
                    task();
                }
            });
        } catch(...) {close();throw;}
    }
    FoldGroupScheduler(const FoldGroupScheduler&)=delete;
    FoldGroupScheduler& operator=(const FoldGroupScheduler&)=delete;
    ~FoldGroupScheduler(){close();}
    template<class Task>
    auto submit(Task task){
        using Result=decltype(task());
        auto work=std::make_shared<std::packaged_task<Result()>>(std::move(task));
        auto future=work->get_future();
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if(closing_)throw std::runtime_error("Scheduler already closing");
            queue_.emplace_back([work]{(*work)();});
        }
        ready_.notify_one();
        return future;
    }
    // All jobs must drain even after an exception: their captures reference
    // the fold's matrices and must not outlive them.
    template<class Task>
    void run(const std::vector<std::size_t>& order,Task task){
        std::vector<std::future<void>> futures;
        futures.reserve(order.size());
        std::exception_ptr failure;
        try{
            for(const auto index:order)futures.push_back(submit([&,index]{task(index);}));
        }catch(...){failure=std::current_exception();}
        for(auto& f:futures)try{f.get();}catch(...){if(!failure)failure=std::current_exception();}
        if(failure)std::rethrow_exception(failure);
    }
private:
    void close(){
        {std::lock_guard<std::mutex> lock(mutex_);closing_=true;}
        ready_.notify_all();
        for(auto& t:threads_)if(t.joinable())t.join();
    }
    std::mutex mutex_;
    std::condition_variable ready_;
    std::deque<std::function<void()>> queue_;
    std::vector<std::thread> threads_;
    bool closing_=false;
};
} // namespace c1
