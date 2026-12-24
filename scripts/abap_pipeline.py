#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ABAP 质量流水线：读源码 → abap-cleaner 清理 → sapcli 写回激活 → 运行/检查

依赖：
  1. sapcli        pip install --user <sapcli源码zip>   → %APPDATA%\\Python\\Python3XX\\Scripts\\sapcli.exe
  2. abap-cleaner  SAP/abap-cleaner stand-alone 版解压   → 内含 abap-cleanerc.exe

用法：
  python scripts/abap_pipeline.py read  ZRPT_XXX              # 读源码到本地 .abap
  python scripts/abap_pipeline.py clean ZRPT_XXX              # 只清理，输出差异预览
  python scripts/abap_pipeline.py push  ZRPT_XXX              # 清理 + 写回 + 激活（推荐）
  python scripts/abap_pipeline.py run   ZRPT_XXX              # 运行程序看输出
  python scripts/abap_pipeline.py atc   ZRPT_XXX              # ATC 代码检查
  python scripts/abap_pipeline.py frag  "<ABAP片段>"          # 跑一次性 ABAP 片段

环境变量（可选）：
  SAPCLI_PATH        sapcli.exe 完整路径
  ABAP_CLEANER_HOME  abap-cleanerc.exe 所在目录
  SAP_ASHOST / SAP_CLIENT / SAP_PORT / SAP_USER / SAP_PASSWORD
"""

import os
import re
import subprocess
import sys
import tempfile
import glob
from pathlib import Path

# ---------------- 连接配置：凭证不进代码，统一走 sap_config.py ----------------
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from sap_config import load as _load_cfg, guard_write as _guard_write
    _c = _load_cfg()
    _FULL_CFG = _c  # 完整配置（含 system_type），写操作闸门要用
    CFG = {
        "ashost": _c["ashost"],
        "client": _c["client"],
        "port": _c["port"],
        "user": _c["user"],
        "password": _c["password"],
        "sysnr": _c["sysnr"],
        "ssl": _c["ssl"],
    }
except SystemExit:
    raise

WORKDIR = Path(os.environ.get("ABAP_WORKDIR", os.path.join(os.getcwd(), "_abap_work")))


def find_sapcli() -> str:
    """定位 sapcli.exe"""
    env = os.environ.get("SAPCLI_PATH")
    if env and Path(env).exists():
        return env
    patterns = [
        os.path.expandvars(r"%APPDATA%\Python\Python*\Scripts\sapcli.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python*\Scripts\sapcli.exe"),
        os.path.expanduser("~/.local/bin/sapcli"),
    ]
    for pat in patterns:
        hits = glob.glob(pat)
        if hits:
            return hits[-1]
    # 最后尝试 PATH
    for name in ("sapcli.exe", "sapcli"):
        for d in os.environ.get("PATH", "").split(os.pathsep):
            cand = Path(d) / name
            if cand.exists():
                return str(cand)
    raise SystemExit("❌ 找不到 sapcli.exe，请设置环境变量 SAPCLI_PATH")


def find_cleaner() -> str:
    """定位 abap-cleanerc.exe"""
    env = os.environ.get("ABAP_CLEANER_HOME")
    candidates = []
    if env:
        candidates.append(Path(env))
    candidates += [
        Path(os.path.expandvars(r"%LOCALAPPDATA%\abapcleaner")),
        Path(os.path.expandvars(r"%USERPROFILE%\.dsh\skills\sap-adt-dev\tools\abapcleaner")),
        Path(os.path.expanduser("~/.local/bin/abapcleaner")),
    ]
    # 允许更深一层（解压后可能多套一层目录）
    for base in candidates:
        if not base.exists():
            continue
        for exe in base.rglob("abap-cleanerc.exe"):
            return str(exe)
    raise SystemExit(
        "❌ 找不到 abap-cleanerc.exe\n"
        "   下载：https://github.com/SAP/abap-cleaner/releases/latest\n"
        "   取 com.sap.adt.abapcleaner.app-win32.win32.x86_64.zip，解压后设 ABAP_CLEANER_HOME 指向该目录"
    )


def sapcli_args() -> list:
    args = [
        find_sapcli(),
        "--ashost", CFG["ashost"],
        "--sysnr", CFG["sysnr"],
        "--client", CFG["client"],
        "--port", CFG["port"],
        "--user", CFG["user"],
        "--password", CFG["password"],
    ]
    if CFG["ssl"].lower() in ("no", "false", "0"):
        args.append("--no-ssl")
    return args


def run(cmd, stdin=None, cwd=None) -> tuple:
    """跑命令，返回 (stdout_bytes, stderr_text, code)"""
    p = subprocess.run(
        cmd,
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
    )
    return p.stdout, p.stderr.decode("utf-8", "replace"), p.returncode


def fix_encoding(raw: bytes) -> str:
    """sapcli 输出是 UTF-8 字节被当 latin-1，转回来"""
    try:
        text = raw.decode("utf-8")
        try:
            return text.encode("latin-1").decode("utf-8")
        except Exception:
            return text
    except Exception:
        return raw.decode("gbk", "replace")


def work_paths(name: str) -> tuple:
    WORKDIR.mkdir(parents=True, exist_ok=True)
    src = WORKDIR / f"{name.lower()}.abap"
    cleaned = WORKDIR / f"{name.lower()}.clean.abap"
    return src, cleaned


def cmd_read(name: str) -> int:
    out, err, code = run(sapcli_args() + ["program", "read", name])
    if code != 0:
        print("❌ 读取失败:", err[:500])
        return code
    src, _ = work_paths(name)
    text = fix_encoding(out)
    # sapcli 会输出 REPORT 行，规范成 LF 行尾
    src.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
    print(f"✅ 已读取 {name} → {src}  ({len(text.splitlines())} 行)")
    return 0


def cmd_clean(name: str, write_back_local: bool = True) -> int:
    src, cleaned = work_paths(name)
    if not src.exists():
        cmd_read(name)
    cleaner = find_cleaner()
    cmd = [
        cleaner,
        "--sourcefile", str(src),
        "--targetfile", str(cleaned),
        "--overwrite",
        "--crlf",
        "--stats",
        "--usedrules",
    ]
    out, err, code = run(cmd)
    text = out.decode("utf-8", "replace")
    print(text.strip()[:2000])
    if err.strip():
        print("[stderr]", err.strip()[:800])
    if code != 0:
        print("❌ 清理失败")
        return code

    # 差异统计
    before = src.read_text(encoding="utf-8", errors="replace").splitlines()
    after = cleaned.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"\n清理前 {len(before)} 行 → 清理后 {len(after)} 行（差 {len(before)-len(after):+d}）")
    print(f"结果文件：{cleaned}")
    return 0


def cmd_push(name: str) -> int:
    """清理 + 写回 + 激活"""
    _guard_write(_FULL_CFG, allow_prd="--allow-prd" in sys.argv)
    src, cleaned = work_paths(name)
    cmd_read(name)
    rc = cmd_clean(name)
    if rc != 0:
        return rc
    # 确认源码有变化才写回，避免无意义版本
    a = src.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    b = cleaned.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    if a.strip() == b.strip():
        print("ℹ️ 清理后无变化，跳过写回")
        return 0
    out, err, code = run(
        sapcli_args() + ["program", "write", name, str(cleaned), "--activate"]
    )
    print(out.decode("utf-8", "replace")[:1500])
    if err.strip():
        print("[stderr]", err.strip()[:800])
    if code != 0:
        print("❌ 写回/激活失败")
        return code
    print(f"✅ 已写回并激活 {name}")
    return 0


def cmd_run(name: str) -> int:
    out, err, code = run(sapcli_args() + ["program", "execute", name])
    text = fix_encoding(out)
    dst = WORKDIR / f"{name.lower()}.run.txt"
    WORKDIR.mkdir(parents=True, exist_ok=True)
    dst.write_text(text, encoding="utf-8")
    lines = text.splitlines()
    data_lines = [l for l in lines if l.startswith("|")]
    print(f"✅ 执行完成：{len(lines)} 行输出，其中表格行 {len(data_lines)}")
    print(f"完整输出：{dst}")
    for l in lines[:12]:
        print(l[:160])
    if err.strip():
        print("[stderr]", err.strip()[:500])
    return code


def cmd_atc(name: str) -> int:
    out, err, code = run(sapcli_args() + ["atc", "run", "program", name, "-o", "human"])
    print(out.decode("utf-8", "replace")[:4000])
    if err.strip():
        print("[stderr]", err.strip()[:800])
    return code


def cmd_frag(fragment: str) -> int:
    out, err, code = run(sapcli_args() + ["abap", "run", "-"], stdin=fragment.encode("utf-8"))
    print(fix_encoding(out)[:8000])
    if err.strip():
        print("[stderr]", err.strip()[:800])
    return code


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    action, target = sys.argv[1], sys.argv[2]
    if action == "read":
        return cmd_read(target)
    if action == "clean":
        return cmd_clean(target)
    if action == "push":
        return cmd_push(target)
    if action == "run":
        return cmd_run(target)
    if action == "atc":
        return cmd_atc(target)
    if action == "frag":
        return cmd_frag(target)
    print(f"未知命令: {action}")
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
