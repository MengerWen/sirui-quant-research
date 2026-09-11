## Windows 本地测试

本仓库在 Windows 上运行 pytest 时，使用 `scripts/run_windows_pytest.py`。它创建独立的无窗口测试进程，检查控制台隔离，限制原生线程数，并保存运行日志、PID、退出码和超时状态。

从仓库根目录执行：

```powershell
python scripts/run_windows_pytest.py --log <本次唯一的日志路径> --timeout 300 -- <明确的测试文件或节点> -v --tb=short
```

一次只运行一批会创建子进程或大量原生线程的本地测试。按具体文件或测试节点选择回归范围；扩大范围前先检查新增测试涉及的进程行为。Linux 测试继续使用对应服务器的资源约束入口。

进程存活检查使用只读查询，例如 `psutil.pid_exists`。Windows 上 `os.kill(pid, 0)` 会进入控制台事件发送路径，不能作为存活探测。排查信号问题时，先在调用边界拦截信号；不得向 Codex 共用的控制台发送测试信号。
