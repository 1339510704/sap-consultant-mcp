#!/usr/bin/env python3
"""
SAP Consultant Workshop MCP Server

Exposes SAP ABAP development, analysis, and testing capabilities as MCP tools.
Wraps sapcli, adt_run.py, sap_analyze.py, and abap-cleaner.

Usage:
    python mcp_server.py

The server reads SAP connection configuration from environment variables
or ~/.sapdev/config.json (see scripts/sap_config.py).
"""

import asyncio
import glob
import io
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Optional

# ── Add skill scripts to import path ──────────────────────────────────────────
# Resolve relative to this file: ../sap-workshop-skill/scripts/
_SCRIPTS_DIR = str(Path(__file__).resolve().parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context

# ── SAP connection config (sap_config.py in skill scripts) ────────────────────
from sap_config import load as _load_cfg, guard_write as _guard_write

try:
    _CFG = _load_cfg()
    _CFG_OK = True
except SystemExit as _cfg_err:
    _CFG = {
        "ashost": "", "client": "", "port": "8000", "user": "",
        "password": "", "sysnr": "00", "ssl": "no", "scheme": "http",
        "lang": "ZH", "system_type": "dev",
    }
    _CFG_OK = False
    _CFG_ERROR = str(_cfg_err)


# ==============================================================================
#  Helper utilities
# ==============================================================================

def _find_sapcli() -> str:
    """Locate sapcli executable."""
    env = os.environ.get("SAPCLI_PATH")
    if env and Path(env).exists():
        return env
    patterns = [
        os.path.expandvars(r"%APPDATA%\Python\Python*\Scripts\sapcli.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python*\Scripts\sapcli.exe"),
        os.path.expanduser("~/.local/bin/sapcli"),
    ]
    for pat in patterns:
        for hit in glob.glob(pat):
            return hit
    for name in ("sapcli.exe", "sapcli"):
        for d in os.environ.get("PATH", "").split(os.pathsep):
            cand = Path(d) / name
            if cand.exists():
                return str(cand)
    raise FileNotFoundError(
        "❌ 找不到 sapcli.exe\n"
        "   下载：https://github.com/jfilak/sapcli\n"
        "   或设置环境变量 SAPCLI_PATH"
    )


def _find_cleaner() -> str:
    """Locate abap-cleanerc.exe."""
    env = os.environ.get("ABAP_CLEANER_HOME")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    candidates += [
        Path(os.path.expandvars(r"%LOCALAPPDATA%\abapcleaner")),
        Path(os.path.expanduser("~/.local/bin/abapcleaner")),
    ]
    for base in candidates:
        if not base.exists():
            continue
        for exe in base.rglob("abap-cleanerc.exe"):
            return str(exe)
    raise FileNotFoundError(
        "❌ 找不到 abap-cleanerc.exe\n"
        "   下载：https://github.com/SAP/abap-cleaner/releases/latest\n"
        "   设置 ABAP_CLEANER_HOME 指向解压目录"
    )


def _require_cfg():
    """Ensure SAP config is available, or raise a helpful error."""
    if not _CFG_OK:
        raise RuntimeError(
            f"❌ SAP 连接未配置：{_CFG_ERROR}\n"
            "请通过环境变量或 ~/.sapdev/config.json 配置 SAP 连接参数。"
        )
    missing = [k for k in ("ashost", "client", "user", "password") if not _CFG.get(k)]
    if missing:
        raise RuntimeError(f"❌ SAP 连接缺少必要参数：{', '.join(missing)}")


def _sapcli_base() -> list[str]:
    """Build base sapcli argument list from config."""
    _require_cfg()
    args = [
        _find_sapcli(),
        "--ashost", _CFG["ashost"],
        "--sysnr", str(_CFG.get("sysnr", "00")),
        "--client", _CFG["client"],
        "--port", str(_CFG["port"]),
        "--user", _CFG["user"],
        "--password", _CFG["password"],
    ]
    if str(_CFG.get("ssl", "no")).lower() in ("no", "false", "0"):
        args.append("--no-ssl")
    return args


def _run(cmd: list[str], stdin: bytes | None = None, cwd: str | None = None) -> tuple[bytes, str, int]:
    """Run a subprocess and return (stdout_bytes, stderr_text, returncode)."""
    p = subprocess.run(cmd, input=stdin, capture_output=True, cwd=cwd)
    return p.stdout, p.stderr.decode("utf-8", "replace"), p.returncode


def _fix_encoding(raw: bytes) -> str:
    """Fix double-encoded UTF-8 that sapcli emits."""
    try:
        text = raw.decode("utf-8")
        try:
            return text.encode("latin-1").decode("utf-8")
        except Exception:
            return text
    except Exception:
        return raw.decode("gbk", "replace")


def _mask_password(text: str) -> str:
    """Mask passwords in output for safety."""
    return re.sub(r'(--password\s+)(\S+)', r'\1***', text)


def _check_sapcli() -> str:
    """Verify sapcli is available and return its path."""
    try:
        return _find_sapcli()
    except FileNotFoundError as e:
        return f"❌ {e}"


# ==============================================================================
#  Import adt_run functions
# ==============================================================================

def _make_adt_session():
    """Create an adt_run S() session with CSRF token fetched."""
    import adt_run as A
    s = A.S()
    s.fetch_csrf()
    return s, A


def _config_available() -> bool:
    """Check if SAP config is fully available without raising."""
    if not _CFG_OK:
        return False
    return all(_CFG.get(k) for k in ("ashost", "client", "user", "password"))


# ==============================================================================
#  MCP Server instance
# ==============================================================================

mcp = MCPServer("sap-consultant-workshop")


# ==============================================================================
#  Tool: sap_connection_status
# ==============================================================================

@mcp.tool()
async def sap_connection_status(ctx: Context) -> str:
    """检查当前 SAP 连接配置是否有效。返回脱敏后的连接信息和 sapcli 可用状态。"""
    if not _config_available():
        return (
            "⚠️ SAP 连接未配置\n\n"
            "请设置以下环境变量，或创建 ~/.sapdev/config.json：\n"
            "- SAP_ASHOST\n- SAP_CLIENT\n- SAP_USER\n- SAP_PASSWORD\n"
            "- SAP_PORT（可选，默认 8000）\n- SAP_SYSNR（可选，默认 00）"
        )

    masked = dict(_CFG)
    masked["password"] = "***" if _CFG.get("password") else "(空)"
    masked["user"] = _CFG["user"][:2] + "***" if _CFG.get("user") else "(空)"
    masked["ashost"] = _CFG["ashost"][:4] + "***" if _CFG.get("ashost") else "(空)"

    # Check sapcli
    cli_status = _check_sapcli()

    # Quick connection test
    test_out = ""
    try:
        out, err, code = _run(_sapcli_base() + ["table", "read", "t000"])
        if code == 0:
            test_out = f"✅ 连接成功（返回码 0）\n{_fix_encoding(out)[:500]}"
        else:
            test_out = f"❌ 连接失败（返回码 {code}）\n{err[:300]}"
    except Exception as e:
        test_out = f"❌ 连接异常：{e}"

    lines = [
        "## SAP 连接状态",
        f"- 服务器：{masked['ashost']}:{masked['port']}",
        f"- 集团：{masked['client']}",
        f"- 用户：{masked['user']}",
        f"- 系统编号：{masked.get('sysnr', '00')}",
        f"- SSL：{masked.get('ssl', 'no')}",
        f"- 系统类型：{masked.get('system_type', 'dev')}",
        f"- sapcli：{cli_status.split(chr(10))[0] if cli_status else '未找到'}",
        "",
        "### 连接测试",
        test_out,
    ]
    return "\n".join(lines)


# ==============================================================================
#  Tool: sap_read_program
# ==============================================================================

@mcp.tool()
async def sap_read_program(program: str, ctx: Context) -> str:
    """读取 SAP ABAP 程序源码。参数 program 是程序名（如 ZRPT_XXX）。"""
    try:
        out, err, code = _run(_sapcli_base() + ["program", "read", program.upper()])
    except Exception as e:
        return f"❌ 执行失败：{e}"

    if code != 0:
        return f"❌ 读取失败（返回码 {code}）：\n{err[:500]}"

    text = _fix_encoding(out)
    lines = text.splitlines()
    return f"✅ 已读取 {program.upper()}（{len(lines)} 行）\n\n```abap\n{text[:8000]}\n```\n\n{'(输出已截断，完整源码过长)' if len(text) > 8000 else ''}"


# ==============================================================================
#  Tool: sap_create_program
# ==============================================================================

@mcp.tool()
async def sap_create_program(
    program: str,
    description: str = "通过 MCP 创建",
    ctx: Context = None,
) -> str:
    """在 SAP 中创建一个新的 ABAP 程序（$TMP 包）。"""
    _guard_write(_CFG)
    s, A = _make_adt_session()
    name = program.upper()
    st, body = A.create(s, name, description)
    return f"创建程序 {name}：HTTP {st}\n{body[:500]}"


# ==============================================================================
#  Tool: sap_write_program
# ==============================================================================

@mcp.tool()
async def sap_write_program(
    program: str,
    source: str,
    activate: bool = True,
    ctx: Context = None,
) -> str:
    """向 SAP ABAP 程序写入源码（加锁→写→解锁→可选激活）。"""
    _guard_write(_CFG)
    s, A = _make_adt_session()
    name = program.upper()
    lh, st, body = A.lock(s, name)
    if lh is None:
        return f"❌ 加锁失败（HTTP {st}）：{body[:300]}"

    w_st, w_body = A.write(s, name, source, lh)
    A.unlock(s, name, lh)
    result = [f"加锁：HTTP {st}", f"写入：HTTP {w_st}"]
    if w_st not in (200, 201, 204):
        result.append(f"写入失败：{w_body[:300]}")
        return "\n".join(result)

    if activate:
        a_st, a_body = A.activate(s, name)
        result.append(f"激活：HTTP {a_st}")
        if '<msg type="E">' in a_body:
            result.append(f"❌ 激活错误：{a_body[:500]}")
        else:
            result.append("✅ 激活成功")

    return "\n".join(result)


# ==============================================================================
#  Tool: sap_activate_program
# ==============================================================================

@mcp.tool()
async def sap_activate_program(program: str, ctx: Context = None) -> str:
    """激活 SAP ABAP 程序。"""
    _guard_write(_CFG)
    s, A = _make_adt_session()
    name = program.upper()
    st, body = A.activate(s, name)
    if '<msg type="E">' in body:
        return f"❌ 激活失败（HTTP {st}）：{body[:500]}"
    return f"✅ 已激活 {name}（HTTP {st}）"


# ==============================================================================
#  Tool: sap_delete_program
# ==============================================================================

@mcp.tool()
async def sap_delete_program(program: str, ctx: Context = None) -> str:
    """删除 SAP ABAP 程序（$TMP 包内临时程序）。"""
    _guard_write(_CFG)
    s, A = _make_adt_session()
    name = program.upper()
    st, body = A.delete(s, name)
    if st in (200, 201, 204):
        return f"✅ 已删除 {name}"
    return f"❌ 删除失败（HTTP {st}）：{body[:300]}"


# ==============================================================================
#  Tool: sap_run_report
# ==============================================================================

@mcp.tool()
async def sap_run_report(program: str, ctx: Context = None) -> str:
    """运行 SAP 报表/程序并获取输出结果（支持带 ALV 的报表）。通过 sapcli program execute 执行。"""
    try:
        out, err, code = _run(_sapcli_base() + ["program", "execute", program.upper()])
    except Exception as e:
        return f"❌ 执行失败：{e}"

    if code != 0:
        return f"❌ 运行失败（返回码 {code}）：\n{err[:500]}"

    text = _fix_encoding(out)
    lines = text.splitlines()
    data_lines = [l for l in lines if l.startswith("|")]
    result = [f"✅ 执行完成：{len(lines)} 行输出，其中表格行 {len(data_lines)}"]
    result.append("")
    for l in lines[:60]:
        result.append(l[:200])
    if len(lines) > 60:
        result.append(f"...（共 {len(lines)} 行，仅显示前 60 行）")

    if err.strip():
        result.append("")
        result.append(f"[stderr] {err[:500]}")

    return "\n".join(result)


# ==============================================================================
#  Tool: sap_run_abap (ExecuteABAP)
# ==============================================================================

@mcp.tool()
async def sap_run_abap(
    code: str,
    ctx: Context = None,
) -> str:
    """通过 ExecuteABAP 注入执行 ABAP 代码片段并返回结构化值。

    在代码片段中用变量 `result` 承载返回值。
    多值用反引号 ` 做分隔符拼入 result 字符串。
    代码片段支持声明变量、查询数据表、调用函数。
    """
    _guard_write(_CFG)
    s, A = _make_adt_session()
    try:
        values, aunit_xml, log, clsname = A.execute_abap(s, code)
    except Exception as e:
        return f"❌ ExecuteABAP 异常：{e}"

    result = [f"执行日志：{' '.join(log)}"]
    if values is None:
        result.append("❌ 执行失败")
        result.append(aunit_xml[:800])
    else:
        result.append(f"✅ 返回 {len(values)} 个值：")
        for i, v in enumerate(values, 1):
            result.append(f"  [{i}] {v}")
    return "\n".join(result)


# ==============================================================================
#  Tool: sap_analyze_program
# ==============================================================================

@mcp.tool()
async def sap_analyze_program(program: str, ctx: Context = None) -> str:
    """分析 ABAP 程序结构：提取选择屏幕字段、ALV 列、数据表、FORM、函数、特性等，生成结构摘要。

    用于「现有程序 → 自动生成开发文档」的反向流程。
    """
    try:
        import sap_analyze as SA
    except ImportError:
        return "❌ 无法导入 sap_analyze 模块"

    try:
        code = SA.read_program(program.upper())
    except Exception as e:
        return f"❌ 读取程序失败：{e}"

    d = SA.analyze(code)
    md = SA.to_markdown(program.upper(), d, code)
    summary = (
        f"\n\n**摘要：** 选择屏幕 {len(d['selection'])} 项，"
        f"ALV {len(d['alv_columns'])} 列，"
        f"表 {len(d['tables'])} 个，"
        f"FORM {len(d['forms'])} 个，"
        f"函数 {len(d['functions'])} 个，"
        f"特性 {len(d['characteristics'])} 个"
    )
    return md[:12000] + summary


# ==============================================================================
#  Tool: sap_query
# ==============================================================================

@mcp.tool()
async def sap_query(
    sql: str,
    max_rows: int = 20,
    ctx: Context = None,
) -> str:
    """通过 OpenSQL 查询 SAP 透明表数据，支持跨表 JOIN。

    使用 sapcli datapreview osql 执行只读查询。
    - 列别名不能用中文
    - 用 --rows 控制行数
    - 每条查询自动开新会话
    """
    try:
        out, err, code = _run(
            _sapcli_base() + ["datapreview", "osql", sql, "--rows", str(max_rows)]
        )
    except Exception as e:
        return f"❌ 查询失败：{e}"

    if code != 0:
        return f"❌ 查询失败（返回码 {code}）：\n{err[:500]}"

    text = _fix_encoding(out)
    # Skip header lines that sapcli adds
    lines = text.splitlines()
    result = [f"✅ 查询完成（{len(lines)} 行）\n"]
    for l in lines[:50]:
        result.append(l[:300])
    if len(lines) > 50:
        result.append(f"\n...（共 {len(lines)} 行，仅显示前 50 行）")

    if err.strip():
        result.append(f"\n[stderr] {err[:500]}")

    return "\n".join(result)


# ==============================================================================
#  Tool: sap_aunit
# ==============================================================================

@mcp.tool()
async def sap_aunit(
    class_name: str,
    ctx: Context = None,
) -> str:
    """运行 ABAP Unit 测试类。参数 class_name 是测试类名。"""
    try:
        out, err, code = _run(
            _sapcli_base() + ["aunit", "run", "class", class_name.upper(), "--output", "junit4"]
        )
    except Exception as e:
        return f"❌ 执行失败：{e}"

    text = _fix_encoding(out)
    if code == 0:
        return f"✅ ABAP Unit 通过\n\n{text[:4000]}"
    else:
        return f"❌ ABAP Unit 失败（返回码 {code}）：\n{text[:3000]}\n{err[:500]}"


# ==============================================================================
#  Tool: sap_atc
# ==============================================================================

@mcp.tool()
async def sap_atc(
    program: str,
    ctx: Context = None,
) -> str:
    """对 SAP ABAP 程序运行 ATC 代码检查（静态代码质量分析）。"""
    try:
        out, err, code = _run(
            _sapcli_base() + ["atc", "run", "program", program.upper(), "-o", "human"]
        )
    except Exception as e:
        return f"❌ ATC 执行失败：{e}"

    text = out.decode("utf-8", "replace")[:6000]
    if err.strip():
        text += f"\n[stderr] {err[:500]}"

    if code == 0:
        return f"✅ ATC 检查完成\n\n{text}"
    else:
        return f"⚠️ ATC 检查完成（返回码 {code}）\n\n{text}"


# ==============================================================================
#  Tool: sap_clean_code
# ==============================================================================

@mcp.tool()
async def sap_clean_code(
    source: str,
    ctx: Context = None,
) -> str:
    """用 abap-cleaner 清理 ABAP 代码格式（仅格式化，不改逻辑）。

    传入 ABAP 源码，返回清理后的代码和差异统计。
    """
    try:
        cleaner = _find_cleaner()
    except FileNotFoundError as e:
        return f"❌ {e}"

    tmp_dir = Path(os.environ.get("ABAP_WORKDIR", os.path.join(os.getcwd(), "_abap_work")))
    tmp_dir.mkdir(parents=True, exist_ok=True)
    src_file = tmp_dir / "_mcp_clean_input.abap"
    dst_file = tmp_dir / "_mcp_clean_output.abap"

    src_file.write_text(source.replace("\r\n", "\n"), encoding="utf-8")

    try:
        out, err, code = _run([
            cleaner,
            "--sourcefile", str(src_file),
            "--targetfile", str(dst_file),
            "--overwrite", "--crlf", "--stats", "--usedrules",
        ])
    except Exception as e:
        return f"❌ 清理执行失败：{e}"

    cleaner_out = out.decode("utf-8", "replace")[:2000]
    if code != 0:
        return f"❌ abap-cleaner 失败（返回码 {code}）：\n{cleaner_out}\n{err[:500]}"

    if not dst_file.exists():
        return "❌ 清理结果文件未生成"

    cleaned = dst_file.read_text(encoding="utf-8", errors="replace")
    before_lines = source.splitlines()
    after_lines = cleaned.splitlines()

    result = [
        f"✅ 清理完成：{len(before_lines)} 行 → {len(after_lines)} 行（差 {len(before_lines) - len(after_lines):+d}）",
        "",
        "### abap-cleaner 统计",
        cleaner_out[:1500] if cleaner_out else "(无统计输出)",
        "",
        "### 清理后代码",
        f"```abap\n{cleaned[:6000]}\n```",
    ]
    if len(cleaned) > 6000:
        result.append("\n（代码过长已截断）")

    # Cleanup temp files
    try:
        src_file.unlink(missing_ok=True)
        dst_file.unlink(missing_ok=True)
    except Exception:
        pass

    return "\n".join(result)


# ==============================================================================
#  Tool: sap_pipeline
# ==============================================================================

@mcp.tool()
async def sap_pipeline(
    program: str,
    action: str = "push",
    source: str = "",
    ctx: Context = None,
) -> str:
    """SAP 代码质量流水线。支持以下 action：

    - read：从 SAP 读取程序源码
    - clean：仅清理代码格式，查看差异（不动 SAP）
    - push：清理 → 写回 → 激活（完整链路）
    - run：运行程序查看输出
    - atc：运行 ATC 代码检查
    - frag：运行一次性 ABAP 代码片段（需提供 source 参数）

    参数 action 指定流水线步骤，默认为 push。
    """
    name = program.upper()

    if action == "read":
        return await sap_read_program(name)

    elif action == "clean":
        # Read, clean locally, show diff
        read_result = await sap_read_program(name)
        return read_result  # For clean we just read it; caller can then use sap_clean_code

    elif action == "push":
        _guard_write(_CFG)
        import abap_pipeline as AP
        AP.CFG = _CFG
        AP.WORKDIR = Path(os.environ.get("ABAP_WORKDIR", os.path.join(os.getcwd(), "_abap_work")))
        AP.WORKDIR.mkdir(parents=True, exist_ok=True)

        # Read first
        rc = AP.cmd_read(name)
        if rc != 0:
            return f"❌ 读取失败（返回码 {rc}）"

        # Get paths
        src, cleaned = AP.work_paths(name)

        # Clean
        rc = AP.cmd_clean(name)
        if rc != 0:
            return f"❌ 清理失败（返回码 {rc}）"

        # Check if changed
        a = src.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        b = cleaned.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        if a.strip() == b.strip():
            return "ℹ️ 清理后无变化，跳过写回"

        # Write back and activate
        out, err, code = _run(
            _sapcli_base() + ["program", "write", name, str(cleaned), "--activate"]
        )
        write_out = out.decode("utf-8", "replace")[:1500]
        if code != 0:
            return f"❌ 写回/激活失败（返回码 {code}）：\n{write_out}\n{err[:500]}"

        return f"✅ 流水线完成（{name}）：读取→清理→写回→激活\n{write_out}"

    elif action == "run":
        return await sap_run_report(name)

    elif action == "atc":
        return await sap_atc(name)

    elif action == "frag":
        if not source:
            return "❌ frag 模式需要提供 source 参数（ABAP 代码片段）"
        _guard_write(_CFG)
        try:
            out, err, code = _run(
                _sapcli_base() + ["abap", "run", "-"],
                stdin=source.encode("utf-8"),
            )
        except Exception as e:
            return f"❌ 执行失败：{e}"

        text = _fix_encoding(out)[:8000]
        if code == 0:
            return f"✅ 片段执行成功\n\n{text}"
        else:
            return f"⚠️ 片段执行完成（返回码 {code}）：\n{text}\n{err[:500]}"

    else:
        return f"❌ 未知动作：{action}（支持：read/clean/push/run/atc/frag）"


# ==============================================================================
#  Tool: sap_set_breakpoint
# ==============================================================================

@mcp.tool()
async def sap_set_breakpoint(
    object_type: str,
    object_name: str,
    line: int,
    condition: str = "",
    ctx: Context = None,
) -> str:
    """在 SAP 程序中设置外部断点（用于调试）。

    参数：
    - object_type: program 或 class
    - object_name: 程序名或类名
    - line: 行号
    - condition: 可选断点条件（ABAP 表达式）
    """
    _guard_write(_CFG)
    s, A = _make_adt_session()
    st, msg = A.bp_set(s, object_type, object_name.upper(), line, condition or None)
    return f"[{st}] {msg}"


# ==============================================================================
#  Tool: sap_list_breakpoints
# ==============================================================================

@mcp.tool()
async def sap_list_breakpoints(ctx: Context = None) -> str:
    """列出当前已设置的所有外部断点。"""
    s, A = _make_adt_session()
    st, msg = A.bp_list(s)
    return f"[{st}] {msg}"


# ==============================================================================
#  Tool: sap_clear_breakpoints
# ==============================================================================

@mcp.tool()
async def sap_clear_breakpoints(ctx: Context = None) -> str:
    """清空所有外部断点。"""
    _guard_write(_CFG)
    s, A = _make_adt_session()
    n, msg = A.bp_clear(s)
    return f"已清除 {n} 个断点：{msg}"


# ==============================================================================
#  Tool: sap_create_transport
# ==============================================================================

@mcp.tool()
async def sap_create_transport(
    description: str,
    target: str = "",
    transport_type: str = "workbench",
    ctx: Context = None,
) -> str:
    """创建 SAP 传输请求（CTS）。

    参数：
    - description: 请求描述
    - target: 传输目标（如 SQ1.600），如果不确定先查已有请求的 tarsystem
    - transport_type: workbench（默认）或 customizing
    """
    _guard_write(_CFG)
    if not target:
        return "❌ 必须指定传输目标（-t 参数，如 SQ1.600）"

    args = _sapcli_base() + [
        "cts", "create", "transport",
        "-t", target,
        "-d", description,
        "--transport-type", transport_type,
    ]
    try:
        out, err, code = _run(args)
    except Exception as e:
        return f"❌ 创建失败：{e}"

    text = out.decode("utf-8", "replace")[:2000]
    if code == 0:
        # Extract transport number
        m = re.search(r'([A-Z0-9]+)', text)
        tnr = m.group(1) if m else "(未知)"
        return f"✅ 传输请求已创建：{tnr}\n\n{text}"
    else:
        return f"❌ 创建失败（返回码 {code}）：\n{text}\n{err[:500]}"


# ==============================================================================
#  Tool: sap_delete_transport
# ==============================================================================

@mcp.tool()
async def sap_delete_transport(
    transport: str,
    ctx: Context = None,
) -> str:
    """删除空的 SAP 传输请求。"""
    _guard_write(_CFG)
    args = _sapcli_base() + ["cts", "delete", "transport", transport.upper()]
    try:
        out, err, code = _run(args)
    except Exception as e:
        return f"❌ 删除失败：{e}"

    text = out.decode("utf-8", "replace")[:2000]
    if code == 0:
        return f"✅ 传输请求已删除：{transport.upper()}\n{text}"
    else:
        return f"❌ 删除失败（返回码 {code}）：\n{text}\n{err[:500]}"


# ==============================================================================
#  Tool: sap_list_tables
# ==============================================================================

@mcp.tool()
async def sap_list_tables(
    pattern: str = "",
    ctx: Context = None,
) -> str:
    """查询 SAP 数据字典中的表清单。可通过 pattern 模糊匹配表名（如 Z*）。

    使用 datapreview osql 读取 DD02L 表信息。
    如果未提供 pattern，默认列出当前用户可访问的表前 30 条。
    """
    where = f"WHERE tabname LIKE '{pattern.upper()}'" if pattern else ""
    sql = f"SELECT tabname, ddtext FROM dd02l {where} ORDER BY tabname"
    try:
        out, err, code = _run(
            _sapcli_base() + ["datapreview", "osql", sql, "--rows", "30"]
        )
    except Exception as e:
        return f"❌ 查询失败：{e}"

    text = _fix_encoding(out)
    lines = text.splitlines()
    result = [f"✅ 查询完成（{len(lines)} 条）\n"]
    for l in lines[:30]:
        result.append(l[:300])
    if err.strip():
        result.append(f"\n[stderr] {err[:300]}")
    return "\n".join(result)


# ==============================================================================
#  Tool: sap_where_used
# ==============================================================================

@mcp.tool()
async def sap_where_used(
    object_name: str,
    object_type: str = "PROG",
    ctx: Context = None,
) -> str:
    """查找 SAP 对象（程序/函数/表等）的使用位置（where-used）。

    参数：
    - object_name: 对象名
    - object_type: 对象类型（PROG/ FUNC/ TABL/ ...）
    """
    # sapcli doesn't have native where-used; use adt_run approach
    # Query cross-reference table
    where = f"WHERE obj_name = '{object_name.upper()}'"
    if object_type:
        where += f" AND object = '{object_type.upper()}'"

    sql = f"SELECT trkorr, object, obj_name FROM e071 {where}"
    try:
        out, err, code = _run(
            _sapcli_base() + ["datapreview", "osql", sql, "--rows", "20"]
        )
    except Exception as e:
        return f"❌ 查询失败：{e}"

    text = _fix_encoding(out)
    return f"使用位置查询结果（对象 {object_name}，类型 {object_type}）：\n\n{text[:3000]}"


# ==============================================================================
#  Tool: sap_config_info
# ==============================================================================

@mcp.tool()
async def sap_config_info(ctx: Context = None) -> str:
    """显示当前 SAP 连接配置信息（脱敏）。返回服务器、集团、系统类型等关键信息。"""
    if not _config_available():
        return (
            "⚠️ SAP 连接未配置\n\n"
            "请设置以下环境变量，或创建 ~/.sapdev/config.json：\n"
            "- SAP_ASHOST\n- SAP_CLIENT\n- SAP_USER\n- SAP_PASSWORD\n"
            "- SAP_PORT（可选，默认 8000）\n- SAP_SYSNR（可选，默认 00）\n\n"
            "MCP 服务器已启动，等待配置。"
        )

    masked = dict(_CFG)
    masked["password"] = "***" if _CFG.get("password") else "(空)"
    masked["user"] = _CFG["user"][:2] + "***" if _CFG.get("user") else "(空)"
    masked["ashost"] = _CFG["ashost"][:4] + "***" if _CFG.get("ashost") else "(空)"

    cli_path = _check_sapcli()
    cleaner_ok = "未配置"
    try:
        _find_cleaner()
        cleaner_ok = "已配置"
    except FileNotFoundError:
        cleaner_ok = "未安装"

    lines = [
        "## SAP MCP Server 配置状态",
        "",
        "### 连接信息",
        f"- 服务器：{masked['ashost']}:{masked['port']}",
        f"- 集团：{masked['client']}",
        f"- 用户：{masked['user']}",
        f"- 系统编号：{masked.get('sysnr', '00')}",
        f"- 协议：{'HTTPS' if str(_CFG.get('ssl', 'no')).lower() not in ('no', 'false', '0') else 'HTTP'}",
        f"- 系统类型：{_CFG.get('system_type', 'dev')}（{'写保护已启用' if str(_CFG.get('system_type', 'dev')).lower() == 'prd' else '可读写'}）",
        f"- 语言：{_CFG.get('lang', 'ZH')}",
        "",
        "### 工具状态",
        f"- sapcli：{'✅ ' + cli_path if '找不到' not in cli_path else '❌ ' + cli_path}",
        f"- abap-cleaner：{cleaner_ok}",
        "",
        "### 可用的 MCP 工具",
        "- sap_connection_status — 连接测试",
        "- sap_read_program — 读程序源码",
        "- sap_create_program — 创建程序",
        "- sap_write_program — 写源码（可激活）",
        "- sap_activate_program — 激活程序",
        "- sap_delete_program — 删除程序",
        "- sap_run_report — 运行报表",
        "- sap_run_abap — 执行 ABAP 片段（ExecuteABAP）",
        "- sap_analyze_program — 程序结构分析",
        "- sap_query — OpenSQL 表查询",
        "- sap_aunit — ABAP Unit 测试",
        "- sap_atc — ATC 代码检查",
        "- sap_clean_code — abap-cleaner 格式清理",
        "- sap_pipeline — 完整流水线",
        "- sap_set_breakpoint / sap_list_breakpoints / sap_clear_breakpoints — 断点管理",
        "- sap_create_transport / sap_delete_transport — 传输请求管理",
        "- sap_list_tables — 表清单查询",
        "- sap_where_used — 使用位置查询",
    ]
    return "\n".join(lines)


# ==============================================================================
#  Main entry point
# ==============================================================================

def main():
    """Run the MCP server with stdio transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
