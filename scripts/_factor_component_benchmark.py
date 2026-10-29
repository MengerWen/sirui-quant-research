"""同输入、交替次序的非插桩组件 CPU 对照。"""
import statistics
import time


def alternate_component(reference, native, *, identity, repetitions=5, warmup=1, calls_per_trial=1):
    functions = dict(python=reference,native=native)
    for _ in range(warmup):
        for function in functions.values():
            function()
    runs = []
    for trial in range(repetitions):
        for mode in (('python','native') if trial % 2 == 0 else ('native','python')):
            calls=[]
            for _ in range(calls_per_trial):
                cpu,wall = time.process_time(),time.perf_counter()
                value = functions[mode]()
                cpu,wall = time.process_time()-cpu,time.perf_counter()-wall
                calls.append(dict(cpu_seconds=cpu,wall_seconds=wall,identity=identity(value)))
                del value
            if any(row['identity'] != calls[0]['identity'] for row in calls):
                raise ValueError('repeated component identities differ')
            runs.append(dict(mode=mode,trial=trial,cpu_seconds=sum(row['cpu_seconds'] for row in calls)/calls_per_trial,
                wall_seconds=sum(row['wall_seconds'] for row in calls)/calls_per_trial,
                identity=calls[0]['identity'],calls=calls))
    if any(row['identity'] != runs[0]['identity'] for row in runs):
        raise ValueError('complete component identities differ')
    return dict(runs=runs,warmup_calls_per_mode=warmup,calls_per_trial=calls_per_trial,
        median_cpu={mode:statistics.median(row['cpu_seconds'] for row in runs if row['mode']==mode)
            for mode in functions},
        cpu_range={mode:[min(row['cpu_seconds'] for row in runs if row['mode']==mode),
            max(row['cpu_seconds'] for row in runs if row['mode']==mode)] for mode in functions})
