import re
from pathlib import Path
import sys

# 显式重定向或写入文件
log_path = Path(r"d:\Pcode\play\agent-team\data\sessions\s_7883f842\scribe_sync.log")
output_path = Path(r"d:\Pcode\play\agent-team\scratch\focus_output.txt")

if not log_path.exists():
    print("Error: scribe_sync.log not found!")
    exit(1)

with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
    content = f.read()

# 找出所有的 Round {round_num} 和对应的 ## current_focus 块
# 注意：有些 round 之后可能没有 ## current_focus 块，或者它可能在 ## 讨论所处阶段 前面
# 我们先按 Round 块进行切分
rounds_data = content.split("============================================================\n")
out_lines = []

for rdata in rounds_data:
    if "Round" not in rdata:
        continue
    # 提取轮次
    r_match = re.search(r"Round (\d+)", rdata)
    if not r_match:
        continue
    round_num = r_match.group(1)
    
    # 寻找 ## current_focus
    focus_match = re.search(r"## current_focus\n(.*?)\n##", rdata, re.DOTALL)
    if focus_match:
        clean_focus = focus_match.group(1).strip().replace("\n", " ")
        out_lines.append(f"Round {round_num} | Focus: {clean_focus}")
    else:
        out_lines.append(f"Round {round_num} | Focus: (none)")

with open(output_path, "w", encoding="utf-8") as f:
    f.write("\n".join(out_lines))

print("focus_output.txt written successfully")
