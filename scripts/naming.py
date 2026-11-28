"""651 产物统一命名与版本号（用户 2026-11-02 定）。

命名公式：``{ProductCode}_V{NNN}_{指令号}_{内容}_{YYYYMMDD_HHMMSS}.{ext}``
- 版本号按「产品代码 + 指令号 + 交付类型」独立递增，三位补零，V001 起，只增不复用。
- 同产品同指令同交付类型在活动目录根部只保留最新一份，旧版移入同目录 ``历史文件/``。
- 兼容旧命名 ``6-5-1_{ProductCode}_{指令号}_{NNN}_{内容}_{时间}.{ext}``：扫描版本号时必须同时
  匹配新旧两种格式（活动目录根部 + 历史文件/），否则会跳号/撞号。

**2026-11-10 08:59 全量裁决（新增现行格式，向后兼容）**：新产出统一用
``{ProductCode}_651_{指令号}_V{NNN}_{内容}_CT_{YYYYMMDD_HHMMSS}.{ext}``（由 ``build_name_v2()``
生成）。取号扫描同时识别三代格式（v2 / v1 / legacy），历史文件仍可正确取号、不跳号；
``build_name()`` 保持原行为不变，供 20+ 处既有章节与历史脚本继续使用。

**统计日期段（用户 2026-11-02 追加要求，仅指令 26 启用）**：文件名除版本号外必须能看出
报告统计的是哪一天/哪一段，格式 ``..._{内容}_统计日期{YYYYMMDD} 或 {YYYYMMDD}-{YYYYMMDD}_{生成时间戳}.{ext}``。
统计日期放「内容」段尾、生成时间戳之前：**前者是数据口径、后者是出报告时刻，两者不可混淆**。
日期段一律不带连字符分隔年月日（与时间戳同风格），只有区间才用 ``-`` 连接起止。
由于统计日期仍在 ``(.+)`` 内，``new_pattern`` 无需改动即可正确取号。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

ARCHIVE_DIRNAME = "历史文件"
#: 归档子目录的别名（用户口语叫「历史」）。**写入只用 ARCHIVE_DIRNAME**，
#: 但**取号必须把别名目录也扫一遍**——否则手工移进 ``历史/`` 的旧版会被漏掉，导致重复编号。
ARCHIVE_ALIASES = ("历史文件", "历史")


def stat_span(days) -> str:
    """把广告统计日列表压成文件名日期段。

    - 单日：``20261101``
    - 区间：``20261010-20261101``（起止用 ``-``，不与 ``_`` 混淆）

    入参为 ``YYYY-MM-DD`` 字符串列表，内部会排序去重；空列表返回空串（调用方决定是否省略）。
    """
    cleaned = sorted({str(d).strip() for d in days if str(d).strip()})
    if not cleaned:
        return ""
    compact = [d.replace("-", "") for d in cleaned]
    if len(compact) == 1:
        return compact[0]
    return f"{compact[0]}-{compact[-1]}"


def new_pattern(product_code: str, instruction: int, exts: str = "txt|html") -> re.Pattern:
    """v1 命名：{code}_V{NNN}_{instr}_{content}_{YYYYMMDD_HHMMSS}.{ext}"""
    return re.compile(
        rf"^{re.escape(product_code)}_V(\d{{3,}})_{instruction}_(.+)_\d{{8}}_\d{{6}}\.(?:{exts})$"
    )


def v2_pattern(product_code: str, instruction: int, exts: str = "txt|html") -> re.Pattern:
    """v2 命名（2026-11-10 裁决）：{code}_651_{instr}_V{NNN}_{content}_CT_{ts}.{ext}

    组 1＝版本号、组 2＝内容段；与 v1 / legacy 保持相同的组语义，便于统一取号。
    """
    return re.compile(
        rf"^{re.escape(product_code)}_651_{instruction}_V(\d{{3,}})_(.+)_CT_\d{{8}}_\d{{6}}\.(?:{exts})$"
    )


def legacy_pattern(product_code: str, instruction: int, exts: str = "txt|html") -> re.Pattern:
    """旧命名：``6-5-1_{code}_{instr}_{NNN}_{content}_{YYYYMMDD_HHMMSS}.{ext}``。

    ``6-5-1_`` 前缀早期并非所有产物都有，故设为可选，避免漏扫历史版本而错编 V001。
    """
    return re.compile(
        rf"^(?:6-5-1_)?{re.escape(product_code)}_{instruction}_(\d{{3,}})_(.+)_\d{{8}}_\d{{6}}\.(?:{exts})$"
    )


def version_of(name: str, product_code: str, instruction: int, exts: str = "txt|html") -> int | None:
    match = _match(name, product_code, instruction, exts)
    return int(match.group(1)) if match else None


def content_of(name: str, product_code: str, instruction: int, exts: str = "txt|html") -> str | None:
    """取文件名里的「内容」段，用于区分同一指令下的不同交付类型。"""
    match = _match(name, product_code, instruction, exts)
    return match.group(2) if match else None


def _match(name: str, product_code: str, instruction: int, exts: str):
    return (new_pattern(product_code, instruction, exts).fullmatch(name)
            or legacy_pattern(product_code, instruction, exts).fullmatch(name)
            or v2_pattern(product_code, instruction, exts).fullmatch(name))


def _accept(name: str, product_code: str, instruction: int, exts: str, content_like) -> bool:
    """content_like 为 None 时不过滤；否则「内容」段必须命中其中任一子串。

    用途：同一指令下有多类互不替代的报告（如指令 28 的「核心词清单」与「十词走势」），
    版本号必须按交付类型各自独立递增，否则两类报告会互相顶掉号码。
    """
    if not content_like:
        return _match(name, product_code, instruction, exts) is not None
    content = content_of(name, product_code, instruction, exts)
    if content is None:
        return False
    return any(tok in content for tok in content_like)


def scan_versions(folders, product_code: str, instruction: int, exts: str = "txt|html",
                  content_like=None) -> list[int]:
    """扫描目录（含 历史文件/、旧式 历史/）中该产品该指令已有的版本号，新命名优先、旧命名兼容。"""
    found = []
    for folder in folders:
        folder = Path(folder)
        candidates = [folder]
        for alias in ARCHIVE_ALIASES:
            archive = folder / alias
            if archive.is_dir():
                candidates.append(archive)
        for base in candidates:
            if not base.exists():
                continue
            for path in base.iterdir():
                if not path.is_file():
                    continue
                if _accept(path.name, product_code, instruction, exts, content_like):
                    found.append(version_of(path.name, product_code, instruction, exts))
    return found


def next_version(folders, product_code: str, instruction: int, exts: str = "txt|html",
                 content_like=None) -> int:
    versions = scan_versions(folders, product_code, instruction, exts, content_like)
    return max(versions, default=0) + 1


def archive_old_versions(folders, product_code: str, instruction: int, exts: str = "txt|html",
                         content_like=None, keep: str | None = None,
                         dry_run: bool = False) -> dict:
    """把同产品、同指令、同交付类型的旧版本移入同目录 ``历史文件/``。

    只做移动、不删除（用户 2026-11-03 定）。``keep`` 指定要保留的文件名；不传则保留版本号最大的一份。
    文件被 Excel/WPS 占用时移动会失败——此时把该文件留在原处并记入 ``failed``，**不得为整齐而删除**。

    返回 ``{"moved": [...], "kept": [...], "failed": [...]}``。
    """
    result = {"moved": [], "kept": [], "failed": []}
    for folder in folders:
        folder = Path(folder)
        if not folder.exists():
            continue
        candidates = []
        for path in folder.iterdir():
            if not path.is_file():
                continue
            if not _accept(path.name, product_code, instruction, exts, content_like):
                continue
            candidates.append((version_of(path.name, product_code, instruction, exts), path))
        if not candidates:
            continue
        candidates.sort(key=lambda x: (x[0], x[1].stat().st_mtime), reverse=True)
        if keep:
            keeper = [p for v, p in candidates if p.name == keep]
            keeper = keeper[0] if keeper else candidates[0][1]
        else:
            keeper = candidates[0][1]
        archive = folder / ARCHIVE_DIRNAME
        for version, path in candidates:
            if path == keeper:
                result["kept"].append(str(path))
                continue
            if dry_run:
                result["moved"].append(f"[dry] {path}")
                continue
            try:
                archive.mkdir(exist_ok=True)
                target = archive / path.name
                if target.exists():
                    target = archive / f"{path.stem}_dup{path.suffix}"
                path.rename(target)
                result["moved"].append(str(target))
            except OSError as exc:  # 被占用 / 权限不足
                result["failed"].append(f"{path}  ({exc})")
    return result


def build_name(product_code: str, version: int, instruction: int, content: str,
               timestamp: str | None = None, ext: str = "html") -> str:
    """v1 格式（保持原行为，历史章节与脚本继续调用）。"""
    timestamp = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{product_code}_V{version:03d}_{instruction}_{content}_{timestamp}.{ext}"


def build_name_v2(product_code: str, version: int, instruction: int, content: str,
                  timestamp: str | None = None, ext: str = "csv") -> str:
    """v2 格式（2026-11-10 08:59 裁决后的现行产出格式）。

    ``PRD-01_651_602_V001_{自定义名称}_CT_20261111_172222.csv``
    版本号由 ``next_version()`` 取得（三代格式混合扫描，历史版本不会跳号）。
    """
    timestamp = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{product_code}_651_{instruction}_V{version:03d}_{content}_CT_{timestamp}.{ext}"
