#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批量文件整理工具 v1.0
=====================
一个带图形界面的批量改名 + 自动分类脚本。

功能：
  1. 批量重命名：前缀 / 后缀、查找替换（支持正则）、大小写转换、空格处理、
     插入日期、序号重命名（模板占位符）。
  2. 自动分类：按扩展名、文件名前缀、关键词、正则捕获组、日期、文件大小
     自动创建子文件夹并归类。
  3. 可视化：执行前实时预览「原名 → 新名 → 目标文件夹」，冲突高亮提示。
  4. 安全：先预览后执行；保留撤销日志，可一键还原。

运行方式：
  python 批量文件整理工具.py
  或双击同目录下的 启动工具.bat
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

# ---------------------------------------------------------------- 常量

ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
UNDO_FILE = ".batch_organizer_undo.json"
CONFIG_FILE = "batch_organizer_config.json"

EXT_PRESETS = {
    "图片": {"jpg", "jpeg", "png", "gif", "bmp", "webp", "svg", "ico", "tif", "tiff", "heic"},
    "文档": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "csv", "rtf", "wps"},
    "视频": {"mp4", "avi", "mkv", "mov", "wmv", "flv", "webm", "m4v", "ts"},
    "音频": {"mp3", "wav", "flac", "aac", "m4a", "ogg", "wma"},
    "压缩包": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz"},
    "程序": {"exe", "msi", "apk", "dmg", "app"},
    "网页代码": {"html", "htm", "css", "js", "json", "xml", "py", "java", "cpp", "go"},
}


def safe_name(name: str) -> str:
    """清理 Windows 文件名中的非法字符。"""
    name = ILLEGAL_CHARS.sub("_", str(name)).strip().strip(".")
    return name or "未命名"


def human_size(num: int) -> str:
    """把字节数格式化为可读大小。"""
    try:
        n = float(num)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


# ---------------------------------------------------------------- 数据模型

@dataclass
class FileItem:
    path: Path
    selected: bool = True
    size: int = 0
    new_name: str = ""
    category: str = ""
    status: str = "ok"        # ok / same / conflict / skip / error
    message: str = ""

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def stem(self) -> str:
        return self.path.stem

    @property
    def ext(self) -> str:
        return self.path.suffix


# ---------------------------------------------------------------- 规则引擎

class RuleEngine:
    """根据配置计算每个文件的新名称与目标分类目录。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    # ---------- 对外主入口 ----------
    def build_preview(self, items: List[FileItem], base: Path) -> None:
        start = self._to_int(self.cfg.get("seq_start", 1), 1)
        step = self._to_int(self.cfg.get("seq_step", 1), 1)
        seq = start
        for item in items:
            if not item.selected:
                item.new_name = item.name
                item.category = ""
                item.status = "skip"
                item.message = "未勾选"
                continue
            item.new_name = self._rename(item, seq)
            item.category = self._classify(item)
            item.status, item.message = self._check(item, base)
            seq += step

    @staticmethod
    def _to_int(value, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    # ---------- 重命名 ----------
    def _rename(self, item: FileItem, seq: int) -> str:
        cfg = self.cfg
        stem, ext = os.path.splitext(item.name)

        # 1) 查找替换（普通文本 / 正则表达式）
        find = cfg.get("find", "")
        if find:
            repl = cfg.get("repl", "")
            flags = 0 if cfg.get("case_sensitive") else re.IGNORECASE
            try:
                if cfg.get("use_regex"):
                    stem = re.sub(find, repl, stem, flags=flags)
                else:
                    stem = re.sub(re.escape(find), lambda _m: repl, stem, flags=flags)
            except re.error:
                pass  # 非法正则：保持原样，不中断

        # 2) 大小写转换
        case_mode = cfg.get("case_mode", "none")
        if case_mode == "upper":
            stem = stem.upper()
        elif case_mode == "lower":
            stem = stem.lower()
        elif case_mode == "title":
            stem = stem.title()

        # 3) 空格处理
        space_mode = cfg.get("space_mode", "none")
        if space_mode == "remove":
            stem = stem.replace(" ", "")
        elif space_mode == "underscore":
            stem = re.sub(r"\s+", "_", stem)
        elif space_mode == "hyphen":
            stem = re.sub(r"\s+", "-", stem)

        # 4) 前缀 / 后缀
        if cfg.get("prefix"):
            stem = cfg["prefix"] + stem
        if cfg.get("suffix"):
            stem = stem + cfg["suffix"]

        # 5) 插入日期
        if cfg.get("date_enabled"):
            try:
                source = cfg.get("date_source", "mtime")
                dt = (datetime.fromtimestamp(item.path.stat().st_mtime)
                      if source == "mtime" else datetime.now())
                text = dt.strftime(cfg.get("date_fmt") or "%Y%m%d")
                stem = text + stem if cfg.get("date_pos") == "prefix" else stem + text
            except OSError:
                pass

        # 6) 序号（最后执行，模板可引用 {old} 保留前面结果）
        if cfg.get("seq_enabled"):
            tpl = cfg.get("seq_tpl") or "{old}_{n:03d}"
            try:
                stem = tpl.format(
                    old=stem,
                    n=seq,
                    n0=seq - 1,
                    ext=ext.lstrip("."),
                    date=datetime.now().strftime("%Y%m%d"),
                )
            except (KeyError, ValueError, IndexError):
                stem = f"{stem}_{seq}"

        return safe_name(stem) + ext

    # ---------- 分类 ----------
    def _classify(self, item: FileItem) -> str:
        cfg = self.cfg
        mode = cfg.get("class_mode", "none")
        if mode == "none":
            return ""

        name = item.new_name or item.name
        stem, ext = os.path.splitext(name)
        # 未匹配处理：选"留在根目录"时返回空串（文件不移动），否则归入指定文件夹
        if cfg.get("fallback_action", "归入文件夹") == "留在根目录（不归类）":
            fallback = ""
        else:
            fallback = cfg.get("fallback") or "未分类"

        if mode == "extension":
            suffix = ext.lower().lstrip(".")
            if not suffix:
                return fallback
            if cfg.get("ext_mode") == "individual":
                return suffix.upper()
            for folder, exts in EXT_PRESETS.items():
                if suffix in exts:
                    return folder
            return fallback

        if mode == "prefix":
            delim = cfg.get("prefix_delim") or "_"
            parts = stem.split(delim)
            count = max(1, self._to_int(cfg.get("prefix_parts", 1), 1))
            value = delim.join(parts[:count]).strip()
            return safe_name(value) if value else fallback

        if mode == "keyword":
            rules = self._parse_keyword_rules(cfg.get("keyword_rules", ""))
            subject = self._keyword_subject(name)
            stem = os.path.splitext(name)[0]
            ext = os.path.splitext(name)[1].lstrip(".").lower()
            # 优先级：精确规则 !关键词 > 后缀规则 *.ext > 包含规则 关键词
            # 具体项目名优先；后缀作为兜底，避免 *.png 抢走 !cc1
            for want_type in ("exact", "ext", "contains"):
                for keyword, folder, is_exact in rules:
                    if not keyword:
                        continue
                    kw = keyword.lower()
                    is_ext_rule = kw.startswith("*.")
                    if want_type == "ext":
                        if is_ext_rule and kw[2:] == ext:
                            return folder
                    elif want_type == "exact":
                        if is_exact and not is_ext_rule and kw in (subject.lower(), stem.lower()):
                            return folder
                    else:
                        if not is_exact and not is_ext_rule and kw in name.lower():
                            return folder
            return fallback

        if mode == "regex":
            pattern = cfg.get("class_regex", "")
            if not pattern:
                return fallback
            try:
                match = re.search(pattern, name)
                if match:
                    value = match.group(match.lastindex) if match.lastindex else match.group(0)
                    if value:
                        return safe_name(value)
            except re.error:
                pass
            return fallback

        if mode == "date":
            dt = None
            if cfg.get("class_date_source") == "name":
                match = re.search(r"(20\d{2})[-_.年]?(\d{1,2})?[-_.月]?(\d{1,2})?", name)
                if match:
                    try:
                        dt = datetime(int(match.group(1)),
                                      int(match.group(2) or 1),
                                      int(match.group(3) or 1))
                    except ValueError:
                        dt = None
            if dt is None:
                try:
                    dt = datetime.fromtimestamp(item.path.stat().st_mtime)
                except OSError:
                    dt = datetime.now()
            return dt.strftime(cfg.get("date_folder_fmt") or "%Y-%m")

        if mode == "size":
            try:
                mb = item.path.stat().st_size / (1024 * 1024)
            except OSError:
                mb = 0
            if mb < 1:
                return "小于1MB"
            if mb < 10:
                return "1-10MB"
            if mb < 100:
                return "10-100MB"
            return "大于100MB"

        return ""

    @staticmethod
    def _keyword_subject(name: str) -> str:
        """提取用于精确匹配的项目主体：去掉扩展名与前导的数字编号。
        例：'489IO触发.png' -> 'IO触发'；'报告_最终.docx' -> '报告_最终'。"""
        stem = os.path.splitext(name)[0]
        return re.sub(r"^\d+", "", stem).strip()

    @staticmethod
    def _parse_keyword_rules(text: str) -> List[Tuple[str, str, bool]]:
        """解析每行规则，返回 (关键词, 文件夹名, 是否精确匹配)。

        语法：
          关键词=文件夹名      包含匹配（默认，关键词出现在文件名任意位置即命中）
          !关键词=文件夹名     精确匹配（仅项目主体完全等于关键词时命中）
          文件夹名:关键词1,关键词2    简写，包含匹配；关键词前加 ! 也可以精确匹配
        """
        rules: List[Tuple[str, str, bool]] = []
        for line in (text or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, folder = line.split("=", 1)
                key = key.strip()
                exact = key.startswith("!")
                if exact:
                    key = key[1:].strip()
                if key:
                    rules.append((key, safe_name(folder.strip()), exact))
            elif ":" in line:
                folder, keys = line.split(":", 1)
                for key in keys.split(","):
                    key = key.strip()
                    exact = key.startswith("!")
                    if exact:
                        key = key[1:].strip()
                    if key:
                        rules.append((key, safe_name(folder.strip()), exact))
        return rules

    # ---------- 冲突检测 ----------
    @staticmethod
    def _check(item: FileItem, base: Path) -> Tuple[str, str]:
        target_dir = base / item.category if item.category else base
        target = target_dir / item.new_name
        try:
            if target.resolve() == item.path.resolve():
                return "same", "未发生变化"
        except OSError:
            pass
        if target.exists():
            return "conflict", "目标位置已存在同名文件"
        return "ok", ""

    # ---------- 执行 ----------
    def execute(self, base: Path, items: List[FileItem]) -> Tuple[List[dict], List[str]]:
        """执行改名与移动，返回 (成功操作列表, 错误信息列表)。"""
        ops: List[dict] = []
        errors: List[str] = []
        auto_rename = self.cfg.get("conflict_mode") == "rename"

        for item in items:
            if not item.selected or item.status in ("same", "skip"):
                continue
            src = item.path
            target_dir = base / item.category if item.category else base
            target = target_dir / item.new_name

            # 执行前重新检测冲突（预览后磁盘状态可能变化）
            if target.exists():
                try:
                    if target.resolve() == src.resolve():
                        continue
                except OSError:
                    pass
                if auto_rename:
                    stem, ext = os.path.splitext(item.new_name)
                    index = 1
                    while True:
                        candidate = target_dir / f"{stem}_{index}{ext}"
                        if not candidate.exists():
                            target = candidate
                            break
                        index += 1
                else:
                    errors.append(f"跳过（目标已存在）：{item.name}")
                    continue

            try:
                if item.category:
                    target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(target))
                ops.append({"src": str(src), "dst": str(target)})
            except (OSError, shutil.Error) as exc:
                errors.append(f"失败：{item.name} -> {exc}")

        if ops:
            log_path = base / UNDO_FILE
            payload = {
                "time": datetime.now().isoformat(timespec="seconds"),
                "base": str(base),
                "ops": ops,
            }
            try:
                log_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
            except OSError as exc:
                errors.append(f"撤销日志写入失败：{exc}")

        return ops, errors


def undo_last(base: Path) -> Tuple[int, List[str]]:
    """撤销上一次操作，返回 (还原数量, 错误信息列表)。"""
    log_path = base / UNDO_FILE
    errors: List[str] = []
    if not log_path.exists():
        return 0, ["没有找到可撤销的操作记录"]

    try:
        payload = json.loads(log_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return 0, [f"读取撤销日志失败：{exc}"]

    restored = 0
    for op in reversed(payload.get("ops", [])):
        src, dst = Path(op.get("src", "")), Path(op.get("dst", ""))
        if not dst.exists():
            errors.append(f"找不到文件：{dst.name}")
            continue
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            # 若原路径被占用，先让出位置
            if src.exists():
                backup = src.with_name(f"{src.stem}_还原冲突_{src.suffix}")
                shutil.move(str(src), str(backup))
            shutil.move(str(dst), str(src))
            restored += 1
        except (OSError, shutil.Error) as exc:
            errors.append(f"还原失败：{dst.name} -> {exc}")

    # 清理本次创建的空目录
    for op in payload.get("ops", []):
        directory = Path(op.get("dst", "")).parent
        if directory == base:
            continue
        try:
            while directory != base and directory.exists() and not any(directory.iterdir()):
                directory.rmdir()
                directory = directory.parent
        except OSError:
            pass

    try:
        log_path.unlink()
    except OSError:
        pass
    return restored, errors


# ---------------------------------------------------------------- 复制文件名

def build_copy_text(items: List[FileItem], base: Path | None, cfg: dict) -> str:
    """根据配置生成要复制的文件名文本。

    支持两种模式：
      1. 自定义模板非空：按模板渲染，占位符 {n} {name} {stem} {ext}
         {path} {rel} {dir}。
      2. 否则：按“序号 + 路径 + 文件名/主名”拼接，各项由配置开关控制。
    """
    template = (cfg.get("copy_template") or "").strip()
    sep_map = {
        "换行": "\n", "逗号": ", ", "空格": " ", "制表符": "\t",
        "分号": "; ", "无分隔": "",
    }

    def resolve_sep(value, custom):
        return (custom if value == "自定义" else sep_map.get(value, value))

    # 行分隔符（行与行之间），兼容直接传入实际字符串
    line_sep = resolve_sep(cfg.get("copy_separator", "\n"), cfg.get("copy_custom_sep", ""))
    # 项分隔符（同一行内文件之间）
    item_sep = resolve_sep(cfg.get("copy_item_sep", "空格"),
                           cfg.get("copy_item_custom_sep", ""))
    # 每行个数
    try:
        per_line = max(1, int(cfg.get("copy_per_line", 1) or 1))
    except (TypeError, ValueError):
        per_line = 1

    try:
        number = int(cfg.get("copy_start", 1) or 1)
    except (TypeError, ValueError):
        number = 1

    lines: List[str] = []
    for item in items:
        path = item.path
        stem, ext = os.path.splitext(path.name)
        full_name = path.name
        try:
            rel = str(path.relative_to(base)) if base else full_name
        except ValueError:
            rel = full_name
        parent = path.parent.name

        if template:
            try:
                line = template.format(
                    n=number, name=full_name, stem=stem, ext=ext,
                    path=str(path), fullpath=str(path), rel=rel, dir=parent,
                )
            except (KeyError, ValueError, IndexError):
                line = template  # 模板写法有误时原样输出，便于用户发现问题
        else:
            if cfg.get("copy_path"):
                mode = cfg.get("copy_path_style", cfg.get("copy_path_mode", "相对路径"))
                if mode == "完整路径":
                    body = str(path)
                elif mode == "父文件夹名":
                    body = (parent + ("\\" if parent else "")) + (
                        full_name if cfg.get("copy_ext") else stem)
                else:
                    body = rel
            else:
                body = full_name if cfg.get("copy_ext") else stem

            if cfg.get("copy_number", cfg.get("copy_seq", False)):
                seq_fmt = cfg.get("copy_number_style", cfg.get("copy_seq_format")) or "{n}. "
                try:
                    body = seq_fmt.format(n=number) + body
                except (KeyError, ValueError, IndexError):
                    body = f"{number}. " + body
            line = body

        lines.append(line)
        number += 1

    if per_line <= 1:
        return line_sep.join(lines)
    # 按每行 N 个分组：组内用项分隔符，组间用行分隔符
    groups = [lines[i:i + per_line] for i in range(0, len(lines), per_line)]
    return line_sep.join(item_sep.join(group) for group in groups)


# ---------------------------------------------------------------- 图形界面

class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("批量文件整理工具  v1.0")
        self.geometry("1240x800")
        self.minsize(1050, 680)
        # 窗口图标：与脚本同目录的 app.ico，缺失时保留系统默认
        try:
            icon_path = Path(__file__).resolve().parent / "app.ico"
            if icon_path.exists():
                self.iconbitmap(str(icon_path))
        except Exception:
            pass

        self.base: Path | None = None
        self.items: List[FileItem] = []
        self.vars: dict = {}
        self.texts: dict = {}

        self._build_ui()
        self._set_status("请选择要整理的文件夹")

    # ---------- 界面搭建 ----------
    def _build_ui(self) -> None:
        # 用系统原生外观，避免clam主题那种"网页化"的观感
        style = ttk.Style(self)
        # 统一字体：界面文字稍大更清晰，表格行高加大并隔行变色
        base_font = ("Microsoft YaHei UI", 10)
        style.configure(".", font=base_font)
        style.configure("Treeview", font=base_font, rowheight=26)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TButton", padding=(10, 5))
        style.configure("TLabelframe.Label", font=("Microsoft YaHei UI", 10, "bold"))
        # 主按钮只用加粗区分，保留系统默认文字色，避免白底白字
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"))
        self._base_font = base_font
        self.columnconfigure(0, weight=1)  # 让内容随窗口宽度伸展，消除右侧留白

        # 顶部：文件夹选择
        top = ttk.Frame(self, padding=(10, 8, 10, 4))
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="文件夹").pack(side="left")
        self.path_var = tk.StringVar(value="")
        ttk.Entry(top, textvariable=self.path_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=8)
        ttk.Button(top, text="选择…", command=self._choose_folder).pack(side="left")
        ttk.Button(top, text="刷新", command=self._load_files).pack(side="left", padx=(6, 0))

        # 中部：左侧文件列表 + 右侧规则面板
        middle = ttk.PanedWindow(self, orient="horizontal")
        middle.grid(row=1, column=0, sticky="nsew", padx=10, pady=4)
        self.rowconfigure(1, weight=3)

        left = ttk.Frame(middle, padding=(0, 0, 6, 0))
        middle.add(left, weight=1)
        self._build_file_list(left)

        right = ttk.Frame(middle)
        middle.add(right, weight=1)
        self._build_rules(right)

        # 底部：预览 + 按钮
        bottom = ttk.Frame(self, padding=(10, 4, 10, 8))
        bottom.grid(row=2, column=0, sticky="nsew")
        self.rowconfigure(2, weight=2)
        self._build_preview(bottom)
        self._build_buttons(bottom)

    def _build_file_list(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="文件列表", padding=6)
        box.pack(fill="both", expand=True)

        frame = ttk.Frame(box)
        frame.pack(fill="both", expand=True)

        columns = ("sel", "name", "size", "ext")
        self.file_tree = ttk.Treeview(frame, columns=columns, show="headings",
                                      selectmode="extended")
        self.file_tree.tag_configure("odd", background="#f7f8fa")
        # 文件名列 stretch 占满剩余宽度，其余固定；避免右侧大片空白
        headings = {"sel": ("选", 38), "name": ("文件名", 300),
                    "size": ("大小", 78), "ext": ("类型", 60)}
        for col, (text, width) in headings.items():
            self.file_tree.heading(col, text=text)
            self.file_tree.column(col, width=width, anchor="center" if col != "name" else "w",
                                  stretch=(col == "name"))
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.file_tree.yview)
        self.file_tree.configure(yscrollcommand=vsb.set)
        self.file_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.file_tree.bind("<Button-1>", self._on_file_click)
        self.file_tree.bind("<Button-3>", self._on_file_right_click)
        self.file_tree.bind("<Control-c>", self._on_ctrl_c)

        bar = ttk.Frame(box)
        bar.pack(fill="x", pady=(6, 0))
        ttk.Button(bar, text="全选", command=lambda: self._select_all(True), width=7).pack(side="left")
        ttk.Button(bar, text="反选", command=self._invert_selection, width=7).pack(side="left", padx=4)
        ttk.Button(bar, text="全不选", command=lambda: self._select_all(False), width=8).pack(side="left")
        self.vars["recursive"] = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="含子文件夹", variable=self.vars["recursive"],
                        command=self._load_files).pack(side="left", padx=(10, 0))
        ttk.Button(bar, text="复制文件名", command=self.copy_filenames,
                   width=11).pack(side="right")

    def _build_rules(self, parent: ttk.Frame) -> None:
        # 滚动容器：标签页内容再多也不会撑高整个窗口，底部按钮始终可见
        canvas = tk.Canvas(parent, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        host = ttk.Frame(canvas)
        host_id = canvas.create_window((0, 0), window=host, anchor="nw")
        host.bind("<Configure>",
                  lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfig(host_id, width=e.width))
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        canvas.bind("<MouseWheel>",
                    lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))

        notebook = ttk.Notebook(host)
        notebook.pack(fill="both", expand=True)
        self._build_rename_tab(notebook)
        self._build_classify_tab(notebook)
        self._build_copy_tab(notebook)
        self._build_option_tab(notebook)

    def _build_rename_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=10)
        notebook.add(tab, text="重命名")

        basic = ttk.LabelFrame(tab, text="基本", padding=8)
        basic.pack(fill="x")
        self._entry(basic, "前缀：", "prefix", 0, width=18)
        self._entry(basic, "后缀：", "suffix", 0, width=18, column=2)
        self._entry(basic, "查找：", "find", 1, width=18)
        self._entry(basic, "替换为：", "repl", 1, width=18, column=2)
        f2 = ttk.Frame(basic)
        f2.grid(row=2, column=0, columnspan=4, sticky="w", pady=4)
        self._check(f2, "正则", "use_regex", side="left")
        self._check(f2, "区分大小写", "case_sensitive", side="left", padx=10)
        self._combo(basic, "大小写：", "case_mode", 3,
                    ["不变", "全大写", "全小写", "首字母大写"], "不变", width=15)
        self._combo(basic, "空格：", "space_mode", 3,
                    ["不变", "删除", "转下划线", "转连字符"], "不变", width=15, column=2)

        date_box = ttk.LabelFrame(tab, text="插入日期", padding=8)
        date_box.pack(fill="x", pady=(8, 0))
        self._check(date_box, "启用", "date_enabled", 0)
        self._entry(date_box, "格式：", "date_fmt", 1, default="%Y%m%d", width=14)
        self._combo(date_box, "来源：", "date_source", 1,
                    ["修改时间", "今天"], "修改时间", width=11, column=2)
        self._combo(date_box, "位置：", "date_pos", 2,
                    ["末尾", "开头"], "末尾", width=11, column=2)

        seq_box = ttk.LabelFrame(tab, text="序号", padding=8)
        seq_box.pack(fill="x", pady=(8, 0))
        self._check(seq_box, "启用", "seq_enabled", 0)
        self._entry(seq_box, "模板：", "seq_tpl", 1, default="{old}_{n:03d}", width=26)
        ttk.Label(seq_box, text="{old}原名  {n}序号  {n:03d}三位",
                  foreground="#6b7280").grid(
                      row=2, column=0, columnspan=4, sticky="w", pady=(2, 4))
        self._entry(seq_box, "起始：", "seq_start", 3, default="1", width=8)
        self._entry(seq_box, "步长：", "seq_step", 3, default="1", width=8, column=2)

    def _build_classify_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=10)
        notebook.add(tab, text="分类")

        top = ttk.Frame(tab)
        top.pack(fill="x")
        self._combo(top, "依据：", "class_mode", 0,
                    ["不分类", "按扩展名", "按文件名前缀", "按关键词", "按正则分组",
                     "按日期", "按文件大小"], "不分类", width=20)

        ext_box = ttk.LabelFrame(tab, text="扩展名", padding=8)
        ext_box.pack(fill="x", pady=(8, 0))
        self._combo(ext_box, "方式：", "ext_mode", 0,
                    ["预设分组", "按扩展名单独建文件夹"], "预设分组", width=22)

        prefix_box = ttk.LabelFrame(tab, text="文件名前缀", padding=8)
        prefix_box.pack(fill="x", pady=(8, 0))
        self._entry(prefix_box, "分隔符：", "prefix_delim", 0, default="_", width=10)
        self._entry(prefix_box, "取前几段：", "prefix_parts", 0, default="1",
                    width=10, column=2)

        kw_box = ttk.LabelFrame(tab, text="关键词（关键词=文件夹名；! 精确；*.后缀 按扩展名）",
                                padding=8)
        kw_box.pack(fill="x", pady=(8, 0))
        text = tk.Text(kw_box, height=5, font=("Consolas", 9))
        text.pack(fill="x")
        text.insert("1.0",
                    "!cc1=CC1触发\n"
                    "!dj=对角测试图像\n"
                    "!fjy=非均匀灯光\n"
                    "!jy=积分球\n"
                    "!参数=参数\n"
                    "!自由=自由触发\n"
                    "*.bmp=bmp\n"
                    "!a=暗场\n"
                    "!zy=自由触发\n"
                    "!cs=参数\n")
        self.texts["keyword_rules"] = text

        regex_box = ttk.LabelFrame(tab, text="正则分组", padding=8)
        regex_box.pack(fill="x", pady=(8, 0))
        self._entry(regex_box, "表达式：", "class_regex", 0,
                    default=r"^(\d{3})", width=30)

        date_box = ttk.LabelFrame(tab, text="日期", padding=8)
        date_box.pack(fill="x", pady=(8, 0))
        self._combo(date_box, "来源：", "class_date_source", 0,
                    ["修改时间", "文件名中提取"], "修改时间", width=14)
        self._entry(date_box, "文件夹格式：", "date_folder_fmt", 0,
                    default="%Y-%m", width=14, column=2)

        tail = ttk.LabelFrame(tab, text="未匹配文件", padding=8)
        tail.pack(fill="x", pady=(8, 0))
        self._combo(tail, "处理方式：", "fallback_action", 0,
                    ["归入文件夹", "留在根目录（不归类）"], "归入文件夹", width=20)
        self._entry(tail, "归入文件夹：", "fallback", 1, default="未分类", width=16)

    def _build_copy_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=10)
        notebook.add(tab, text="复制文件名")

        content = ttk.LabelFrame(tab, text="内容", padding=8)
        content.pack(fill="x")
        self._check(content, "序号", "copy_number", 0)
        self._entry(content, "起始：", "copy_start", 0, default="1", width=6, column=2)
        self._combo(content, "格式：", "copy_number_style", 1,
                    ["1. ", "1、", "[1] ", "01. ", "第1 "], "1. ", width=10)
        self._check(content, "路径", "copy_path", 2)
        self._combo(content, "形式：", "copy_path_style", 2,
                    ["完整路径", "相对路径", "父文件夹名"], "完整路径",
                    width=12, column=2)
        self._check(content, "扩展名", "copy_ext", 3)

        layout = ttk.LabelFrame(tab, text="排版", padding=8)
        layout.pack(fill="x", pady=(8, 0))
        self._entry(layout, "每行：", "copy_per_line", 0, default="1", width=6)
        ttk.Label(layout, text="个").grid(row=0, column=2, sticky="w")
        self._combo(layout, "行间：", "copy_separator", 1,
                    ["换行", "逗号", "空格", "分号", "自定义"], "换行", width=10)
        self._combo(layout, "项间：", "copy_item_sep", 1,
                    ["空格", "制表符", "逗号", "分号", "换行", "自定义"],
                    "空格", width=10, column=2)
        self._entry(layout, "自定义行：", "copy_custom_sep", 2, default=", ", width=8)
        self._entry(layout, "自定义项：", "copy_item_custom_sep", 2,
                    default=" ", width=8, column=2)

        tpl = ttk.LabelFrame(tab, text="自定义模板（优先于“内容”）", padding=8)
        tpl.pack(fill="x", pady=(8, 0))
        self._entry(tpl, "模板：", "copy_template", 0, default="", width=34)
        ttk.Label(tpl, text="{n}序号 {name}全名 {stem}主名 {ext}扩展名 {path}路径 {rel}相对 {dir}父目录",
                  foreground="#6b7280").grid(
                      row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(12, 0))
        ttk.Button(bar, text="复制勾选的文件", command=self.copy_filenames).pack(side="left")
        ttk.Button(bar, text="预览", command=self._preview_copy).pack(side="left", padx=6)

    def _build_option_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=10)
        notebook.add(tab, text="选项")

        run_box = ttk.LabelFrame(tab, text="执行", padding=8)
        run_box.pack(fill="x")
        self._combo(run_box, "同名冲突：", "conflict_mode", 0,
                    ["跳过不处理", "自动加序号", "覆盖原文件"], "跳过不处理", width=16)
        self.vars["include_hidden"] = tk.BooleanVar(value=False)
        ttk.Checkbutton(run_box, text="包含隐藏文件",
                        variable=self.vars["include_hidden"]).grid(
                            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        cfg_box = ttk.LabelFrame(tab, text="规则配置", padding=8)
        cfg_box.pack(fill="x", pady=(8, 0))
        bar = ttk.Frame(cfg_box)
        bar.pack(fill="x")
        ttk.Button(bar, text="保存规则", command=self._save_config).pack(side="left")
        ttk.Button(bar, text="加载规则", command=self._load_config).pack(side="left", padx=6)

        help_box = ttk.LabelFrame(tab, text="说明", padding=8)
        help_box.pack(fill="both", expand=True, pady=(8, 0))
        help_text = (
            "1. 选择文件夹，文件显示在左侧，点第一列勾选要处理的文件。\n"
            "2. 在重命名 / 分类标签页配置规则，点“生成预览”检查结果。\n"
            "3. 确认无误后点“执行整理”；不满意可点“撤销上次”还原。\n"
            "4. 复制文件名：工具栏按钮、右键菜单或 Ctrl+C；格式在“复制文件名”页设置。\n\n"
            "说明：只有勾选的文件会被处理；冲突文件默认跳过，不会覆盖。"
            "撤销记录保存在源文件夹的 .batch_organizer_undo.json。"
        )
        box = tk.Text(help_box, wrap="word", font=("", 9), padx=4, pady=4)
        box.pack(fill="both", expand=True)
        box.insert("1.0", help_text)
        box.configure(state="disabled")

    def _build_preview(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="预览", padding=6)
        box.pack(fill="both", expand=True)

        frame = ttk.Frame(box)
        frame.pack(fill="both", expand=True)

        columns = ("old", "new", "folder", "status")
        self.preview_tree = ttk.Treeview(frame, columns=columns, show="headings")
        # 四列按比例 stretch 铺满；状态列留出足够宽度显示文字
        cols = (("old", "原文件名", 300, True), ("new", "新文件名", 300, True),
                ("folder", "目标文件夹", 200, True), ("status", "状态", 150, False))
        for col, text, width, stretch in cols:
            self.preview_tree.heading(col, text=text)
            self.preview_tree.column(col, width=width, anchor="w", stretch=stretch)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.preview_tree.yview)
        self.preview_tree.configure(yscrollcommand=vsb.set)
        self.preview_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        # 隔行底色提升长列表可读性（浅灰，不用彩色以免花哨）
        self.preview_tree.tag_configure("odd", background="#f7f8fa")
        self.preview_tree.tag_configure("conflict", foreground="#b91c1c")
        self.preview_tree.tag_configure("same", foreground="#4b5563")
        self.preview_tree.tag_configure("skip", foreground="#6b7280")

    def _build_buttons(self, parent: ttk.Frame) -> None:
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="生成预览", command=self._preview).pack(side="left")
        ttk.Button(bar, text="执行整理", command=self._execute,
                   style="Accent.TButton").pack(side="left", padx=6)
        ttk.Button(bar, text="撤销上次", command=self._undo).pack(side="left")
        ttk.Button(bar, text="复制文件名", command=self.copy_filenames).pack(side="left", padx=6)
        self.status_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.status_var).pack(side="left", padx=12)
        ttk.Button(bar, text="退出", command=self.destroy).pack(side="right")

    # ---------- 控件辅助 ----------
    def _entry(self, parent, label, key, row, default="", width=18, column=0) -> None:
        tk.Label(parent, text=label, font=getattr(self, "_base_font", ("", 10))).grid(
            row=row, column=column, sticky="w", padx=(0, 6), pady=3)
        var = tk.StringVar(value=default)
        ttk.Entry(parent, textvariable=var, width=width).grid(
            row=row, column=column + 1, sticky="w", pady=3)
        self.vars[key] = var

    def _combo(self, parent, label, key, row, values, default, width=18, column=0) -> None:
        tk.Label(parent, text=label, font=getattr(self, "_base_font", ("", 10))).grid(
            row=row, column=column, sticky="w", padx=(0, 6), pady=3)
        var = tk.StringVar(value=default)
        combo = ttk.Combobox(parent, textvariable=var, values=values, width=width, state="readonly")
        combo.grid(row=row, column=column + 1, sticky="w", pady=3)
        self.vars[key] = var

    def _check(self, parent, text, key, row=None, side=None, padx=0) -> None:
        var = tk.BooleanVar(value=False)
        widget = ttk.Checkbutton(parent, text=text, variable=var)
        self.vars[key] = var
        if side is not None:
            widget.pack(side=side, padx=padx)
        else:
            widget.grid(row=row, column=0, columnspan=2, sticky="w", pady=3)

    # ---------- 配置收集 ----------
    def _collect(self) -> dict:
        cfg: dict = {}
        for key, var in self.vars.items():
            if isinstance(var, (tk.StringVar, tk.BooleanVar, tk.IntVar)):
                cfg[key] = var.get()
        cfg["keyword_rules"] = self.texts["keyword_rules"].get("1.0", "end-1c")
        # 把界面显示值映射为引擎内部值
        mapping = {
            "case_mode": {"不变": "none", "全大写": "upper", "全小写": "lower", "首字母大写": "title"},
            "space_mode": {"不变": "none", "删除": "remove",
                           "转下划线": "underscore", "转连字符": "hyphen"},
            "date_source": {"修改时间": "mtime", "今天": "now"},
            "date_pos": {"末尾": "suffix", "开头": "prefix"},
            "class_mode": {"不分类": "none", "按扩展名": "extension", "按文件名前缀": "prefix",
                           "按关键词": "keyword", "按正则分组": "regex",
                           "按日期": "date", "按文件大小": "size"},
            "ext_mode": {"预设分组": "preset",
                         "按扩展名单独建文件夹": "individual"},
            "class_date_source": {"修改时间": "mtime", "文件名中提取": "name"},
            "conflict_mode": {"跳过不处理": "skip", "自动加序号": "rename", "覆盖原文件": "skip"},
        }
        for key, table in mapping.items():
            cfg[key] = table.get(cfg.get(key), cfg.get(key))
        return cfg

    # ---------- 文件操作 ----------
    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(title="选择要整理的文件夹")
        if folder:
            self.base = Path(folder)
            self._load_files()

    def _load_files(self) -> None:
        if self.base is None:
            self._set_status("请先选择目标文件夹")
            return
        if not self.base.is_dir():
            messagebox.showerror("错误", "选择的路径不是有效文件夹")
            return

        self.path_var.set(str(self.base))
        self.items.clear()
        recursive = bool(self.vars.get("recursive", tk.BooleanVar(value=False)).get())
        include_hidden = bool(self.vars.get("include_hidden", tk.BooleanVar(value=False)).get())

        try:
            paths = (self.base.rglob("*") if recursive else self.base.glob("*"))
            for path in paths:
                if not path.is_file():
                    continue
                if path.name == UNDO_FILE or path.name == CONFIG_FILE:
                    continue
                if not include_hidden and path.name.startswith("."):
                    continue
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                self.items.append(FileItem(path=path, size=size))
        except OSError as exc:
            messagebox.showerror("错误", f"读取文件夹失败：{exc}")
            return

        self.items.sort(key=lambda item: item.name.lower())
        self._refresh_file_tree()
        self._refresh_preview()
        self._set_status(f"已加载 {len(self.items)} 个文件"
                         + ("（含子文件夹）" if recursive else ""))

    def _refresh_file_tree(self) -> None:
        self._check_anchor = None  # 刷新后清除 Shift 连选锚点
        self.file_tree.delete(*self.file_tree.get_children())
        for index, item in enumerate(self.items):
            tags = ("odd",) if index % 2 else ()
            self.file_tree.insert(
                "", "end", iid=str(index),
                values=("✓" if item.selected else "", item.name,
                        human_size(item.size), item.ext or "-"),
                tags=tags)

    def _on_file_click(self, event) -> None:
        if self.file_tree.identify_region(event.x, event.y) != "cell":
            return
        if self.file_tree.identify_column(event.x) != "#1":
            return
        iid = self.file_tree.identify_row(event.y)
        if not iid or not iid.isdigit():
            return
        idx = int(iid)
        if idx >= len(self.items):
            return
        shift = bool(event.state & 0x0001)  # Shift 修饰键
        anchor = getattr(self, "_check_anchor", None)
        if shift and anchor is not None and anchor < len(self.items):
            # 按住 Shift：把锚点到当前行之间的文件一次性设为相同勾选状态
            lo, hi = sorted((anchor, idx))
            target = self.items[anchor].selected
            if not target:  # 锚点未勾选时，Shift 连选按"勾选"处理
                target = True
            for j in range(lo, hi + 1):
                self.items[j].selected = target
                self.file_tree.set(str(j), "sel", "✓" if target else "")
        else:
            item = self.items[idx]
            item.selected = not item.selected
            self.file_tree.set(iid, "sel", "✓" if item.selected else "")
            self._check_anchor = idx
        if self.preview_tree.get_children():
            self._preview()

    def _select_all(self, value: bool) -> None:
        for item in self.items:
            item.selected = value
        self._refresh_file_tree()
        if self.preview_tree.get_children():
            self._preview()

    def _invert_selection(self) -> None:
        for item in self.items:
            item.selected = not item.selected
        self._refresh_file_tree()
        if self.preview_tree.get_children():
            self._preview()

    # ---------- 预览 / 执行 ----------
    def _preview(self) -> None:
        if self.base is None:
            messagebox.showinfo("提示", "请先选择目标文件夹")
            return
        if not self.items:
            messagebox.showinfo("提示", "当前文件夹中没有可处理的文件")
            return
        engine = RuleEngine(self._collect())
        try:
            engine.build_preview(self.items, self.base)
        except Exception as exc:  # 防止界面因异常规则崩溃
            messagebox.showerror("预览失败", str(exc))
            return
        self._refresh_preview()
        counts = self._count_status()
        self._set_status(
            f"预览完成：可处理 {counts['ok']} 个，未变化 {counts['same']} 个，"
            f"冲突 {counts['conflict']} 个，未勾选 {counts['skip']} 个")

    def _refresh_preview(self) -> None:
        self.preview_tree.delete(*self.preview_tree.get_children())
        for index, item in enumerate(self.items):
            if item.status == "skip" and not item.new_name:
                continue
            status_text = {
                "ok": "可处理", "same": "未变化", "conflict": "冲突，将跳过",
                "skip": "未勾选", "error": "错误",
            }.get(item.status, item.status)
            tags = (item.status, "odd") if index % 2 else (item.status,)
            self.preview_tree.insert(
                "", "end", iid=str(index),
                values=(item.name, item.new_name or "-",
                        item.category or "（根目录）", status_text),
                tags=tags)

    def _count_status(self) -> dict:
        counts = {"ok": 0, "same": 0, "conflict": 0, "skip": 0, "error": 0}
        for item in self.items:
            counts[item.status] = counts.get(item.status, 0) + 1
        return counts

    # ---------- 复制文件名 ----------
    def _copy_config(self) -> dict:
        """把复制相关的界面值转换成引擎所需配置。"""
        cfg = {
            "copy_number": bool(self.vars["copy_number"].get()),
            "copy_start": self.vars["copy_start"].get(),
            "copy_path": bool(self.vars["copy_path"].get()),
            "copy_ext": bool(self.vars["copy_ext"].get()),
            "copy_custom_sep": self.vars["copy_custom_sep"].get(),
            "copy_item_custom_sep": self.vars["copy_item_custom_sep"].get(),
            "copy_per_line": self.vars["copy_per_line"].get(),
            "copy_template": self.vars["copy_template"].get(),
        }
        number_style = {
            "1. ": "{n}. ", "1、": "{n}、", "[1] ": "[{n}] ",
            "01. ": "{n:02d}. ", "第1 ": "第{n} ",
        }
        path_style = {
            "完整路径": "完整路径", "相对路径": "相对路径", "父文件夹名": "父文件夹名",
        }
        cfg["copy_number_style"] = number_style.get(
            self.vars["copy_number_style"].get(), "{n}. ")
        cfg["copy_path_style"] = path_style.get(
            self.vars["copy_path_style"].get(), "完整路径")
        # 行间/项间分隔直接传模式名，由 build_copy_text 统一解析；
        # 兼容旧配置文件里“每行一个”的写法。
        line_sep = self.vars["copy_separator"].get()
        cfg["copy_separator"] = "\n" if line_sep == "每行一个" else line_sep
        cfg["copy_item_sep"] = self.vars["copy_item_sep"].get()
        return cfg

    def _selected_items(self) -> List[FileItem]:
        return [item for item in self.items if item.selected]

    def _write_clipboard(self, items: List[FileItem]) -> None:
        """生成文本并写入系统剪贴板。"""
        if not items:
            messagebox.showinfo("提示", "没有勾选任何文件，请先勾选")
            return
        try:
            text = build_copy_text(items, self.base, self._copy_config())
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update()  # 确保剪贴板内容提交，窗口关闭后仍可用
            self._set_status(f"已复制 {len(items)} 个文件名到剪贴板")
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc))

    def copy_filenames(self) -> None:
        """复制勾选的文件名（工具栏按钮 / 底部按钮统一入口）。"""
        self._write_clipboard(self._selected_items())

    def _on_ctrl_c(self, event) -> str:
        """Ctrl+C 快捷键：优先复制当前高亮行，否则复制勾选的文件。"""
        iids = self.file_tree.selection()
        if iids:
            items = [self.items[int(iid)] for iid in iids if iid.isdigit()
                     and int(iid) < len(self.items)]
            if items:
                self._write_clipboard(items)
                return "break"
        self.copy_filenames()
        return "break"

    def _on_file_right_click(self, event) -> None:
        """文件列表右键菜单：快捷复制文件名。"""
        iid = self.file_tree.identify_row(event.y)
        menu = tk.Menu(self, tearoff=0)
        row_items: List[FileItem] = []
        if iid and iid.isdigit() and int(iid) < len(self.items):
            if iid not in self.file_tree.selection():
                self.file_tree.selection_set(iid)
            row_items = [self.items[int(iid)]]
            menu.add_command(
                label="复制此文件名",
                command=lambda: self._write_clipboard(row_items))
        menu.add_command(label="复制勾选的文件名", command=self.copy_filenames)
        menu.add_separator()
        menu.add_command(label="全选", command=lambda: self._select_all(True))
        menu.add_command(label="取消全选", command=lambda: self._select_all(False))
        menu.post(event.x_root, event.y_root)

    def _preview_copy(self) -> None:
        """弹窗预览将要复制的文本，不写入剪贴板。"""
        items = self._selected_items()
        if not items:
            messagebox.showinfo("提示", "没有勾选任何文件，请先勾选")
            return
        try:
            text = build_copy_text(items, self.base, self._copy_config())
        except Exception as exc:
            messagebox.showerror("预览失败", str(exc))
            return
        window = tk.Toplevel(self)
        window.title(f"复制内容预览（{len(items)} 项）")
        window.geometry("620x420")
        box = tk.Text(window, wrap="none", font=("Consolas", 10), padx=8, pady=8)
        box.pack(fill="both", expand=True, side="left")
        scrollbar = ttk.Scrollbar(window, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(fill="y", side="right")
        box.insert("1.0", text)
        box.configure(state="disabled")
        ttk.Button(window, text="关闭", command=window.destroy).pack(pady=6)

    def _execute(self) -> None:
        if self.base is None:
            messagebox.showinfo("提示", "请先选择目标文件夹")
            return

        # 执行前用当前规则重新计算，避免使用过期预览结果
        engine = RuleEngine(self._collect())
        try:
            engine.build_preview(self.items, self.base)
        except Exception as exc:
            messagebox.showerror("规则错误", str(exc))
            return
        self._refresh_preview()
        counts = self._count_status()
        if counts["ok"] == 0:
            messagebox.showinfo("提示", "没有可处理的文件，请检查规则或勾选状态")
            return
        summary = (f"即将处理 {counts['ok']} 个文件"
                   + (f"，跳过 {counts['conflict']} 个冲突文件" if counts["conflict"] else "")
                   + "。\n\n确定继续执行吗？")
        if not messagebox.askyesno("确认执行", summary):
            return

        engine = RuleEngine(self._collect())
        ops, errors = engine.execute(self.base, self.items)
        self._load_files()
        self._refresh_preview()

        if errors:
            messagebox.showwarning("执行完成（部分跳过）",
                                   f"成功处理 {len(ops)} 个文件。\n\n" + "\n".join(errors[:12]))
        else:
            messagebox.showinfo("执行完成",
                                f"成功处理 {len(ops)} 个文件。\n如需还原，请点击【撤销上次】。")
        self._set_status(f"执行完成：成功 {len(ops)} 个，跳过/失败 {len(errors)} 个")

    def _undo(self) -> None:
        if self.base is None:
            messagebox.showinfo("提示", "请先选择目标文件夹")
            return
        if not (self.base / UNDO_FILE).exists():
            messagebox.showinfo("提示", "当前文件夹没有可撤销的操作")
            return
        if not messagebox.askyesno("确认撤销", "将把上次整理的文件还原到原来位置和名称，确定吗？"):
            return
        restored, errors = undo_last(self.base)
        self._load_files()
        self._refresh_preview()
        if errors:
            messagebox.showwarning("撤销完成（部分失败）",
                                   f"已还原 {restored} 个文件。\n\n" + "\n".join(errors[:12]))
        else:
            messagebox.showinfo("撤销完成", f"已还原 {restored} 个文件。")
        self._set_status(f"撤销完成：还原 {restored} 个文件")

    # ---------- 配置保存 / 加载 ----------
    def _save_config(self) -> None:
        path = Path(__file__).with_name(CONFIG_FILE)
        try:
            path.write_text(json.dumps(self._collect(), ensure_ascii=False, indent=2),
                            encoding="utf-8")
            messagebox.showinfo("成功", f"规则已保存到：\n{path}")
        except OSError as exc:
            messagebox.showerror("失败", str(exc))

    def _load_config(self) -> None:
        path = Path(__file__).with_name(CONFIG_FILE)
        if not path.exists():
            messagebox.showinfo("提示", "还没有保存过规则")
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            messagebox.showerror("失败", str(exc))
            return

        reverse = {
            "case_mode": {"none": "不变", "upper": "全大写", "lower": "全小写", "title": "首字母大写"},
            "space_mode": {"none": "不变", "remove": "删除",
                           "underscore": "转下划线", "hyphen": "转连字符"},
            "date_source": {"mtime": "修改时间", "now": "今天"},
            "date_pos": {"suffix": "末尾", "prefix": "开头"},
            "class_mode": {"none": "不分类", "extension": "按扩展名", "prefix": "按文件名前缀",
                           "keyword": "按关键词", "regex": "按正则分组",
                           "date": "按日期", "size": "按文件大小"},
            "ext_mode": {"preset": "预设分组",
                         "individual": "按扩展名单独建文件夹"},
            "class_date_source": {"mtime": "修改时间", "name": "文件名中提取"},
            "conflict_mode": {"skip": "跳过不处理", "rename": "自动加序号"},
        }
        for key, var in self.vars.items():
            if key in data and isinstance(var, tk.StringVar):
                value = data[key]
                var.set(reverse.get(key, {}).get(value, value))
            elif key in data and isinstance(var, tk.BooleanVar):
                var.set(bool(data[key]))
        if "keyword_rules" in data:
            self.texts["keyword_rules"].delete("1.0", "end")
            self.texts["keyword_rules"].insert("1.0", data["keyword_rules"])
        self._set_status("规则已加载")

    def _set_status(self, text: str) -> None:
        self.status_var.set(text)


# ---------------------------------------------------------------- 入口

def main() -> None:
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
