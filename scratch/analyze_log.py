import sys
from pathlib import Path

# 设置标准输出为utf-8
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

session_dir = Path(r"d:\Pcode\play\agent-team\data\sessions\s_7883f842")
log_path = session_dir / "scribe_sync.log"

out_lines = []
if log_path.exists():
    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if "Strategist" in line or "战略" in line or "路线图" in line or "维度" in line:
                out_lines.append(line.strip())

output_path = Path(r"d:\Pcode\play\agent-team\scratch\log_analysis.txt")
with open(output_path, "w", encoding="utf-8") as f:
    f.write("\n".join(out_lines))

print(f"Logged {len(out_lines)} matching lines to log_analysis.txt")
