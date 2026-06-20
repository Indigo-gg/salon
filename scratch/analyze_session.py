import json
from pathlib import Path
import sys

# 设置标准输出为utf-8
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

session_dir = Path(r"d:\Pcode\play\agent-team\data\sessions\s_7883f842")
transcript_path = session_dir / "transcript.jsonl"
output_path = Path(r"d:\Pcode\play\agent-team\scratch\analysis_output.txt")

with open(transcript_path, "r", encoding="utf-8") as f:
    lines = [json.loads(line) for line in f if line.strip()]

out_lines = []
out_lines.append(f"Total entries: {len(lines)}")

# Count types
types = {}
for line in lines:
    t = line.get("speech_type") or line.get("event") or "unknown"
    types[t] = types.get(t, 0) + 1
out_lines.append("\nEntry types:")
for t, count in types.items():
    out_lines.append(f"  {t}: {count}")

# Print moderator notices
out_lines.append("\nSystem notices (moderator):")
for line in lines:
    if line.get("agent_id") == "moderator":
        out_lines.append(f"Round {line.get('round')}: {line.get('content')}")

# Print first few speech contents and stances if any
out_lines.append("\nFirst 6 turns of speeches:")
turn_count = 0
for line in lines:
    if line.get("speech_type") in ["Thesis", "New_Angle", "Extend", "Dissent"]:
        out_lines.append(f"Round {line.get('round')} | {line.get('agent_name')} ({line.get('agent_id')}): {line.get('content')[:200]}...")
        turn_count += 1
        if turn_count >= 15:
            break

with open(output_path, "w", encoding="utf-8") as f:
    f.write("\n".join(out_lines))

print("Analysis written to analysis_output.txt")
