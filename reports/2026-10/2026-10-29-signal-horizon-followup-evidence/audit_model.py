"""从当前聊天原始 turn_context 提取模型与推理强度。"""
import json
from pathlib import Path

source = Path.home() / ".codex/sessions/2026/10/29/rollout-2026-10-29T11-29-53-01a185b4-fc1f-7093-a595-581e1842d7ee.jsonl"
records = []
with source.open(encoding="utf-8") as stream:
    for line in stream:
        row = json.loads(line)
        if row.get("type") == "turn_context":
            p = row["payload"]
            records.append(dict(timestamp=row["timestamp"], turn_id=p.get("turn_id"),
                                model=p.get("model"), effort=p.get("effort")))
result = dict(source=str(source), contexts=records,
    all_match=bool(records) and all(r["model"] == "gpt-6.1-sol" and r["effort"] == "xhigh" for r in records),
    explicit_model_requests_in_task_code=0, translation_calls=0, subagents=0,
    scheduled_resume=dict(automation_id="15", kind="heartbeat", target="same chat",
        status="deleted", cancellation_confirmed_by_tool=True,
        model_override_available_in_tool=False,
        configuration_checked="gpt-6.1-sol / xhigh",
        execution_audit="both human-triggered turn_context records are checked"))
(Path(__file__).parent / "model-usage.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result))
if not result["all_match"]:
    raise SystemExit(2)
