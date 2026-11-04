"""在已授权的单股来源进程中做一次有界只读调用栈采样。"""


def _sirui_sample_running_bbo_once():
    import hashlib
    import json
    import os
    from pathlib import Path
    import sys
    import threading
    import time
    from collections import Counter

    argv=list(sys.argv)
    if '--grid-side-only' not in argv or argv[argv.index('--code')+1]!='688825':
        return
    control=Path(argv[argv.index('--control')+1])
    if not str(control).startswith('/home/wenjie/.local/state/sirui/sse-latest-20261103-01a19eb6/takeover-01a19ff8/'):
        return
    target=control/'diagnostics';target.mkdir(exist_ok=True)
    main=threading.main_thread().ident

    def sample():
        began,cpu=time.monotonic(),time.thread_time()
        previous=began;maximum_gap=0.;ticks=0;maximum_threads=0
        counts=Counter();extrema={}
        try:
            while time.monotonic()-began<20 and time.thread_time()-cpu<.5:
                now=time.monotonic();maximum_gap=max(maximum_gap,now-previous);previous=now
                frames=sys._current_frames();maximum_threads=max(maximum_threads,len(frames));ticks+=1
                for ident,frame in frames.items():
                    while frame is not None:
                        filename=frame.f_code.co_filename;function=frame.f_code.co_name
                        if ('formal_bbo' in filename or 'sse_bbo_grid' in filename or 'concurrent/futures' in filename):
                            counts[(ident==main,filename,function,frame.f_lineno)]+=1
                            values=frame.f_locals
                            for name in ('capacity','used','remaining','candidate_count'):
                                value=values.get(name)
                                if isinstance(value,int):
                                    key=function+':'+name
                                    extrema[key]=max(extrema.get(key,0),value)
                            for name in ('events','bounds','starts','boundaries'):
                                value=values.get(name)
                                if value is not None:
                                    try:
                                        key=function+':len_'+name
                                        extrema[key]=max(extrema.get(key,0),len(value))
                                    except TypeError:
                                        pass
                            del values
                        frame=frame.f_back
                frames.clear();del frames
                time.sleep(.05)
            record=dict(pid=os.getpid(),main_thread=main,samples=ticks,
                wall_seconds=time.monotonic()-began,cpu_seconds=time.thread_time()-cpu,
                maximum_sampling_gap_seconds=maximum_gap,maximum_threads=maximum_threads,
                argv_sha256=hashlib.sha256(json.dumps(argv).encode()).hexdigest(),extrema=extrema,
                stacks=[dict(main_thread=k[0],file=k[1],function=k[2],line=k[3],samples=v)
                    for k,v in counts.most_common(80)],read_only=True,recurring_monitor=False)
            from algobench.durable_control import durable_json
            path=target/('stack-'+str(time.time_ns())+'.json');durable_json(path,record)
            print(json.dumps(dict(event='runtime_stack_sample_complete',path=str(path),samples=ticks)),flush=True)
        except BaseException as error:
            print(json.dumps(dict(event='runtime_stack_sample_error',error=repr(error))),flush=True)

    threading.Thread(target=sample,name='sse-bbo-bounded-stack-sample',daemon=True).start()


_sirui_sample_running_bbo_once()
del _sirui_sample_running_bbo_once
