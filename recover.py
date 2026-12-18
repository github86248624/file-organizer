# -*- coding: utf-8 -*-
"""
批量文件整理工具 —— 应急恢复脚本

用途：当「批量文件整理工具.py」被意外损坏（打不开、全是空字节、
语法报错等）时，运行本脚本把它恢复成完好版本。

用法：
    双击「恢复工具.bat」，或命令行执行：
        python recover.py
        python recover.py --from-history     # 强制从会话记录重建（忽略备份）
        python recover.py <目标文件路径>      # 恢复指定位置的文件

恢复来源（按顺序）：
    1. 同目录的「批量文件整理工具_备份.py」（默认，最可靠）
    2. WorkBuddy 会话记录里的全部写入/编辑历史（备份不可用时的兜底）

安全措施：
    - 恢复前把损坏文件另存为 .corrupt.时间戳 留证
    - 只有校验通过（UTF-8 + 语法编译 + 关键类存在）才会覆盖目标
    - 目标文件完好时默认不动作，不会误覆盖你正在用的版本
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

MAIN = "批量文件整理工具.py"
BACKUP = "批量文件整理工具_备份.py"
HISTORY_GLOB = ".workbuddy/projects/*/*.jsonl"


def check_health(path: Path) -> tuple[bool, str]:
    """检查脚本文件是否健康，返回 (是否健康, 说明)"""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return False, f"无法读取：{exc}"
    if len(raw) < 2000:
        return False, f"文件过小：{len(raw)} 字节"
    nulls = raw.count(b"\x00")
    if nulls:
        return False, f"含 {nulls} 个空字节（已损坏）"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return False, f"UTF-8 解码失败：{exc}"
    try:
        compile(text, str(path), "exec")
    except SyntaxError as exc:
        return False, f"语法错误：{exc}"
    if "class App" not in text or "class RuleEngine" not in text:
        return False, "缺少关键类定义"
    return True, f"正常（{len(raw)} 字节 / {len(text.splitlines())} 行）"


def collect_history_ops() -> list[tuple[float, str, dict]]:
    """从 WorkBuddy 会话记录中收集针对主脚本的全部 Write / Edit 操作"""
    ops: list[tuple[float, str, dict]] = []
    for journal in Path.home().glob(HISTORY_GLOB):
        try:
            lines = journal.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except (ValueError, TypeError):
                continue
            if record.get("type") != "function_call":
                continue
            name = record.get("name")
            if name not in ("Write", "Edit"):
                continue
            args = record.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (ValueError, TypeError):
                    continue
            if not isinstance(args, dict):
                continue
            if MAIN not in str(args.get("file_path", "")):
                continue
            ops.append((float(record.get("timestamp") or 0), name, args))
    ops.sort(key=lambda item: item[0])
    return ops


def rebuild_from_history() -> str:
    """按时间顺序重放会话记录中的写入/编辑，得到脚本内容"""
    ops = collect_history_ops()
    if not ops:
        raise RuntimeError("会话记录中找不到该脚本的写入历史")

    content: str | None = None
    applied = skipped = 0
    for _timestamp, name, args in ops:
        if name == "Write":
            value = args.get("content")
            if isinstance(value, str):
                content = value
                applied += 1
        elif content is not None:
            old = args.get("old_string", "")
            new = args.get("new_string", "")
            if old and old in content:
                content = content.replace(old, new, 1)
                applied += 1
            else:
                skipped += 1

    if not content:
        raise RuntimeError("未能从会话记录重建出脚本内容")
    print(f"  重放记录：应用 {applied} 项，跳过 {skipped} 项（历史失败操作）")
    return content


def preserve_corrupt(path: Path) -> None:
    """若目标文件已损坏，另存一份留证"""
    if not path.exists():
        return
    healthy, _ = check_health(path)
    if healthy:
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    keep = path.with_name(f"{path.stem}.corrupt.{stamp}{path.suffix}")
    try:
        shutil.copy2(path, keep)
        print(f"  已留存损坏文件：{keep.name}")
    except OSError as exc:
        print(f"  警告：无法留存损坏文件：{exc}")


def main() -> int:
    here = Path(__file__).resolve().parent
    positional = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    force_history = "--from-history" in sys.argv
    target = Path(positional[0]) if positional else here / MAIN

    print("=" * 62)
    print("批量文件整理工具 —— 应急恢复")
    print("=" * 62)
    print(f"目标文件：{target}")

    healthy, message = check_health(target)
    print(f"当前状态：{message}")
    if healthy and not force_history:
        print("目标文件完好，无需恢复（如需强制重建可加 --from-history）。")
        return 0

    source: bytes | None = None
    label = ""

    if not force_history:
        backup = here / BACKUP
        if backup.exists():
            ok_backup, backup_message = check_health(backup)
            print(f"备份文件：{backup_message}")
            if ok_backup:
                source = backup.read_bytes()
                label = "完好备份"

    if source is None:
        print("备份不可用，尝试从 WorkBuddy 会话记录重建……")
        try:
            # 会话记录中存的是 LF，Windows 上的原脚本是 CRLF，统一换行符以字节级还原
            source = rebuild_from_history().replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
            label = "会话记录重建"
        except Exception as exc:
            print(f"重建失败：{exc}")
            print("请把备份文件放回本目录后重试。")
            return 1

    # 先写临时文件并校验，通过后才覆盖目标
    temporary = target.with_name(f"{target.stem}.rebuild.tmp")
    temporary.write_bytes(source)
    ok_new, new_message = check_health(temporary)
    if not ok_new:
        temporary.unlink(missing_ok=True)
        print(f"恢复内容校验失败：{new_message}，已放弃写入。")
        return 1

    preserve_corrupt(target)
    shutil.move(str(temporary), str(target))
    print(f"恢复成功：来源={label}，{new_message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
