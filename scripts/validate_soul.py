"""Soul YAML 校验脚本

用法：
    python scripts/validate_soul.py config/souls/philosopher_east/
    python scripts/validate_soul.py config/souls/philosopher_east/strategies/dissent.yaml

校验内容：
- YAML 语法正确性
- Pydantic schema（缺字段、类型错误）
- tool id 唯一性
- tone trigger 合法性
- 字数统计
"""

from __future__ import annotations

import sys
from pathlib import Path

# 确保项目根目录在 sys.path 中
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import yaml
from pydantic import ValidationError

from src.agents.soul_schema import StrategyModule


VALID_INTENT_TRIGGERS = {"deconstruct", "invite", "ground", "bridge", "unsettle", "crystallize"}
VALID_POSITION_TRIGGERS = {"first", "named", "follow", "rejoin"}
VALID_ENERGY_TRIGGERS = {"high", "medium", "low"}


def validate_yaml_file(path: Path) -> list[str]:
    """校验单个 YAML 策略文件，返回错误列表。"""
    errors: list[str] = []
    rel = path.name

    # 1. YAML 语法
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        errors.append(f"[{rel}] YAML 语法错误: {e}")
        return errors

    if not isinstance(raw, dict):
        errors.append(f"[{rel}] YAML 顶层必须是字典，实际是 {type(raw).__name__}")
        return errors

    # 2. Pydantic schema 校验
    try:
        module = StrategyModule(**raw)
    except ValidationError as e:
        for err in e.errors():
            loc = " -> ".join(str(x) for x in err["loc"])
            errors.append(f"[{rel}] Schema 错误 ({loc}): {err['msg']}")
        return errors  # schema 不通过，后续检查无意义

    # 3. tool id 唯一性
    tool_ids = [t.id for t in module.tools]
    seen_ids: set[str] = set()
    for tid in tool_ids:
        if tid in seen_ids:
            errors.append(f"[{rel}] 重复的 tool id: '{tid}'")
        seen_ids.add(tid)

    # 4. trigger 合法性
    for tool in module.tools:
        for trigger in tool.intent_trigger:
            if trigger not in VALID_INTENT_TRIGGERS:
                errors.append(f"[{rel}] tool '{tool.id}' 的 intent_trigger 包含未知值: '{trigger}'")
        for trigger in tool.position_trigger:
            if trigger not in VALID_POSITION_TRIGGERS:
                errors.append(f"[{rel}] tool '{tool.id}' 的 position_trigger 包含未知值: '{trigger}'")

    for tone in module.tones:
        if tone.trigger_energy and tone.trigger_energy not in VALID_ENERGY_TRIGGERS:
            errors.append(f"[{rel}] tone '{tone.id}' 的 trigger_energy 包含未知值: '{tone.trigger_energy}'")
        if tone.trigger_position and tone.trigger_position not in VALID_POSITION_TRIGGERS:
            errors.append(f"[{rel}] tone '{tone.id}' 的 trigger_position 包含未知值: '{tone.trigger_position}'")

    # 5. 字数统计
    preamble_len = len(module.preamble.strip())
    for tool in module.tools:
        instr_len = len(tool.instruction.strip())
        if instr_len < 20:
            errors.append(f"[{rel}] tool '{tool.id}' 的 instruction 过短 ({instr_len} 字)，可能不完整")
    if preamble_len < 10:
        errors.append(f"[{rel}] preamble 过短 ({preamble_len} 字)")

    return errors


def print_report(path: Path, errors: list[str]) -> None:
    """打印单个文件的校验报告。"""
    rel = path.relative_to(path.parent.parent) if path.parent.parent != path else path
    if errors:
        print(f"\n  ❌ {rel}")
        for err in errors:
            print(f"     {err}")
    else:
        # 打印字数统计
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            module = StrategyModule(**raw)
            preamble_len = len(module.preamble.strip())
            tools_count = len(module.tools)
            tones_count = len(module.tones)
            total_tool_chars = sum(len(t.instruction.strip()) for t in module.tools)
            total_tone_chars = sum(len(t.instruction.strip()) for t in module.tones)
            goals_chars = len(module.goals.primary.strip()) + len(module.goals.taboo.strip())
            total = preamble_len + total_tool_chars + total_tone_chars + goals_chars
            print(
                f"  ✅ {rel.name:<20} "
                f"preamble={preamble_len}字, "
                f"{tools_count}个工具({total_tool_chars}字), "
                f"{tones_count}个语气({total_tone_chars}字), "
                f"目标={goals_chars}字, "
                f"总计={total}字"
            )
        except Exception:
            print(f"  ✅ {rel}")


def main() -> None:
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

    if len(sys.argv) < 2:
        print("用法: python scripts/validate_soul.py <soul_dir_or_yaml_file>")
        print("示例: python scripts/validate_soul.py config/souls/philosopher_east/")
        sys.exit(1)

    target = Path(sys.argv[1]).resolve()

    if not target.exists():
        print(f"❌ 路径不存在: {target}")
        sys.exit(1)

    # 单个文件
    if target.is_file() and target.suffix in (".yaml", ".yml"):
        errors = validate_yaml_file(target)
        print_report(target, errors)
        sys.exit(1 if errors else 0)

    # 目录：扫描 strategies/*.yaml
    if target.is_dir():
        strategies_dir = target / "strategies"
        if not strategies_dir.is_dir():
            print(f"❌ 目录中没有 strategies/ 子目录: {target}")
            sys.exit(1)

        yaml_files = sorted(strategies_dir.glob("*.yaml")) + sorted(strategies_dir.glob("*.yml"))
        if not yaml_files:
            print(f"⚠️  strategies/ 中没有 YAML 文件: {strategies_dir}")
            sys.exit(0)

        print(f"\n🔍 校验 Soul 策略文件: {target.name}")
        print(f"   找到 {len(yaml_files)} 个 YAML 文件\n")

        all_errors: list[str] = []
        for f in yaml_files:
            errors = validate_yaml_file(f)
            all_errors.extend(errors)
            print_report(f, errors)

        print(f"\n{'─' * 60}")
        if all_errors:
            print(f"❌ 发现 {len(all_errors)} 个问题")
            sys.exit(1)
        else:
            print(f"✅ 全部通过")
            sys.exit(0)

    print(f"❌ 不支持的路径类型: {target}")
    sys.exit(1)


if __name__ == "__main__":
    main()
