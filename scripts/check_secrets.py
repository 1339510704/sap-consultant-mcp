#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布前凭证自检 —— 扫描仓库里有没有硬编码的密码 / 主机 / Token。

设计目标：零依赖（只用标准库），Windows / Linux / macOS 都能跑，
既能本地手工跑，也能在 CI 里当门禁。

用法:
    py -3 scripts/check_secrets.py              # 扫 git 已跟踪的文件（默认，推荐）
    py -3 scripts/check_secrets.py --all        # 扫工作区全部文件（含未跟踪）
    py -3 scripts/check_secrets.py <路径> ...   # 只扫指定文件 / 目录

退出码:
    0 = 干净，可以发布
    1 = 发现疑似凭证，必须处理后再推

处理建议:
    1. 能删就删：凭证不该出现在代码里
    2. 必须留示例：把值改成 CHANGE_ME / <your-token> 这类占位符
    3. 确属误报：在那一行末尾加注释 `check-secrets:ignore`

安全说明:
    本脚本自己包含若干"像密钥"的正则，扫描时会被排除（见 SKIP_SELF）。
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# 扫描时整文件跳过（本脚本自身含正则样例，必然自匹配）
SKIP_SELF = {"scripts/check_secrets.py"}

# 目录 / 后缀跳过
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", "build", "dist", ".idea", ".vscode"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf",
                 ".zip", ".gz", ".7z", ".exe", ".dll", ".so", ".dylib", ".woff", ".woff2"}

# 命中即停的行内放行标记
ALLOW_MARK = "check-secrets:ignore"

# 占位符白名单：这些"值"不算泄漏
PLACEHOLDER = re.compile(
    r"^(change[_-]?me.*|your[_-].*|example.*|placeholder|dummy|sample|test|none|null|nil|"
    r"true|false|\*+|<.*>|\$\{.*\}|x{3,}|\.{3,}|-+|0|1)$",
    re.IGNORECASE,
)

# ── 高危：命中即报 ────────────────────────────────────────────────────────────
HIGH = [
    ("私钥文件内容", re.compile(r"-----BEGIN (RSA |EC |OPENSSH |PGP |DSA )?PRIVATE KEY-----")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("OpenAI / 通用 sk- Key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("带凭证的连接串", re.compile(r"\b(?:jdbc|mongodb(?:\+srv)?|mysql|postgres(?:ql)?|redis|amqp)://[^\s:@/]+:[^\s@/]+@")),
    ("SAP 连接串", re.compile(r"\b(?:ashost|host|server|sysid)\s*[=:]\s*[\"']?(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", re.I)),
]

# ── 中危：key = "值" 形式的赋值 ───────────────────────────────────────────────
ASSIGN = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|sap[_-]?password|sap[_-]?user)\b"
    r"\s*[=:]\s*"
    r"[\"']?([^\"'\s,;)}\]]+)"
)

# ── 中危：内网 IP（排除回环 / 全零 / 文档保留段）────────────────────────────
IPV4 = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
IP_ALLOW = {"127.0.0.1", "0.0.0.0", "255.255.255.255", "192.0.2.1", "10.0.0.0"}

# ── 低危：真实邮箱（可能是个人 / 公司信息）──────────────────────────────────
EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
EMAIL_ALLOW = re.compile(r"(@example\.(com|org|net)$|noreply|no-reply|@users\.noreply\.github\.com$)", re.I)


class Hit:
    __slots__ = ("path", "line_no", "rule", "excerpt")

    def __init__(self, path, line_no, rule, excerpt):
        self.path = path
        self.line_no = line_no
        self.rule = rule
        self.excerpt = excerpt

    def __str__(self):
        return f"{self.path}:{self.line_no}  [{self.rule}]  {self.excerpt}"


def _git_tracked_files():
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=REPO_ROOT, capture_output=True, check=True,
        ).stdout.decode("utf-8", "replace")
        return [p for p in out.split("\0") if p]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def _walk(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            yield Path(dirpath) / name


def _collect(targets, scan_all):
    if targets:
        out = []
        for t in targets:
            p = Path(t)
            if p.is_file():
                out.append(p)
            elif p.is_dir():
                out.extend(_walk(p))
        return out

    if scan_all:
        return list(_walk(REPO_ROOT))

    tracked = _git_tracked_files()
    if tracked is not None:
        return [REPO_ROOT / p for p in tracked]
    return list(_walk(REPO_ROOT))


def _excerpt(line: str, needle: str = "") -> str:
    s = line.strip()
    if len(s) > 110:
        if needle and needle in s:
            i = s.find(needle)
            s = s[max(0, i - 40): i + 70]
            s = ("…" if i > 40 else "") + s + "…"
        else:
            s = s[:107] + "…"
    return s


def scan_file(path: Path):
    hits = []
    try:
        raw = path.read_bytes()
    except OSError:
        return hits
    if b"\0" in raw[:2048]:          # 二进制
        return hits

    text = raw.decode("utf-8", "replace")
    rel = path.relative_to(REPO_ROOT).as_posix() if str(path).startswith(str(REPO_ROOT)) else str(path)
    if rel in SKIP_SELF:
        return hits

    for i, line in enumerate(text.splitlines(), 1):
        if ALLOW_MARK in line:
            continue

        for rule, rx in HIGH:
            m = rx.search(line)
            if not m:
                continue
            # SAP 连接串规则第 1 组是 IP，回环放行
            if rule == "SAP 连接串" and m.group(1) in IP_ALLOW:
                continue
            hits.append(Hit(rel, i, rule, _excerpt(line, m.group(0))))
            break
        else:
            # 赋值型
            m = ASSIGN.search(line)
            if m and not PLACEHOLDER.match(m.group(2)):
                val = m.group(2)
                if not re.search(r"(environ|getenv|\$\(|%[A-Z_]+%|\$\{|getpass|input\()", line):
                    hits.append(Hit(rel, i, "硬编码凭证赋值", _excerpt(line, val)))
                    continue

            # 内网 IP
            for m in IPV4.finditer(line):
                ip = m.group(0)
                if ip in IP_ALLOW:
                    continue
                if any(int(o) > 255 for o in m.groups()):
                    continue
                if re.search(r"(version|ver\.|v)" + re.escape(ip), line, re.I):
                    continue
                hits.append(Hit(rel, i, "硬编码 IP", _excerpt(line, ip)))
                break

            # 邮箱
            m = EMAIL.search(line)
            if m and not EMAIL_ALLOW.search(m.group(0)):
                hits.append(Hit(rel, i, "邮箱地址", _excerpt(line, m.group(0))))

    return hits


def _force_utf8_console() -> None:
    """Windows 控制台默认 GBK，emoji / 特殊字符会炸；强制切 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main() -> int:
    _force_utf8_console()
    ap = argparse.ArgumentParser(description="扫描仓库里的硬编码凭证")
    ap.add_argument("paths", nargs="*", help="只扫指定文件 / 目录")
    ap.add_argument("--all", action="store_true", help="扫工作区全部文件（含未跟踪）")
    ap.add_argument("-q", "--quiet", action="store_true", help="只输出结论")
    args = ap.parse_args()

    files = _collect(args.paths, args.all)
    all_hits = []
    for f in files:
        all_hits.extend(scan_file(f))

    if not args.quiet:
        print(f"🔍 扫描 {len(files)} 个文件（根目录：{REPO_ROOT}）\n")

    if not all_hits:
        print("✅ 干净：未发现硬编码凭证 / 内网地址 / 个人邮箱。")
        return 0

    print(f"❌ 发现 {len(all_hits)} 处疑似泄漏：\n")
    for h in all_hits:
        print("   " + str(h))
    print("\n处理办法：删除真实值 → 换成 CHANGE_ME 之类占位符 → 误报行加 `check-secrets:ignore`")
    return 1


if __name__ == "__main__":
    sys.exit(main())
