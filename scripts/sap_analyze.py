#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
ABAP 程序结构分析器——用于「现有程序 → 自动生成开发文档」的反向流程

读一个 ABAP 程序的源码，提取出文档需要的结构化信息：
  选择屏幕字段、ALV 列定义、涉及的数据表、FORM 拆分、调用的函数、特性取值点

输出 Markdown 摘要，供人和 AI 快速理解程序，再补业务描述生成开发申请文档。

用法：
  python sap_analyze.py ZRPT_XXX                  # 从 SAP 读源码分析
  python sap_analyze.py --file xxx.abap           # 分析本地源码文件
  python sap_analyze.py ZRPT_XXX --out digest.md  # 结果写文件

典型流程（现有程序生成文档）：
  1) python sap_analyze.py ZRPT_XXX --out digest.md
  2) 读 digest.md 理解程序做什么
  3) python gen_dev_req.py --module X --program ZRPT_XXX --name 功能名 --bg ... --logic ...
"""

import argparse
import os
import re
import subprocess
import sys


def find_sapcli() -> str:
    import glob
    env = os.environ.get("SAPCLI_PATH")
    if env and os.path.exists(env):
        return env
    for pat in (os.path.expandvars(r"%APPDATA%\Python\Python*\Scripts\sapcli.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python*\Scripts\sapcli.exe")):
        hits = glob.glob(pat)
        if hits:
            return hits[-1]
    return "sapcli"


def load_sap_config() -> dict:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from sap_config import load
    return load()


def read_program(name: str) -> str:
    cfg = load_sap_config()
    args = [find_sapcli(),
            "--ashost", cfg["ashost"], "--sysnr", cfg.get("sysnr", "00"),
            "--client", cfg["client"], "--port", str(cfg["port"]),
            "--user", cfg["user"], "--password", cfg["password"]]
    if str(cfg.get("ssl", "no")).lower() in ("no", "false", "0"):
        args.append("--no-ssl")
    args += ["program", "read", name]
    r = subprocess.run(args, capture_output=True)
    if r.returncode != 0:
        raise SystemExit("读取程序失败：" + r.stderr.decode("utf-8", "replace")[:400])
    raw = r.stdout
    # sapcli 中文是双重编码，尽量转回
    try:
        text = raw.decode("utf-8")
        try:
            return text.encode("latin-1").decode("utf-8")
        except Exception:
            return text
    except Exception:
        return raw.decode("gbk", "replace")


def analyze(code: str) -> dict:
    """从源码提取文档所需结构"""
    out = {}

    # 1) 选择屏幕
    sel = []
    for m in re.finditer(r'SELECT-OPTIONS\s*:?\s*(\w+)\s+FOR\s+([\w~\-]+)([^.]*)', code, re.I):
        flags = m.group(3) or ""
        sel.append({
            "name": m.group(1),
            "ref": m.group(2),
            "obligatory": "OBLIGATORY" in flags.upper(),
            "default": (re.search(r"DEFAULT\s+['\"]?([^'\"\s]+)", flags, re.I) or [None, ""])[1]
            if re.search(r"DEFAULT", flags, re.I) else "",
            "kind": "区间多选",
        })
    for m in re.finditer(r'PARAMETERS\s*:?\s*(\w+)\s+(?:TYPE\s+([\w\-~]+))?([^.]*)', code, re.I):
        flags = m.group(3) or ""
        kind = "复选框" if re.search(r"AS\s+CHECKBOX", flags, re.I) else "单值"
        dm = re.search(r"DEFAULT\s+['\"]?([^'\"\s]+)", flags, re.I)
        sel.append({
            "name": m.group(1),
            "ref": m.group(2) or "",
            "obligatory": "OBLIGATORY" in flags.upper(),
            "default": dm.group(1) if dm else "",
            "kind": kind,
        })
    out["selection"] = sel

    # 2) ALV 列（fieldname + seltext 成对，以 APPEND 为结束标记）
    cols = []
    # 主写法：ls_fc-fieldname = 'X'.  ... ls_fc-seltext_m = '标题'.  APPEND ls_fc TO gt_fieldcat.
    for m in re.finditer(
            r'(\w+)-fieldname\s*=\s*[\'"]([^\'"]+)[\'"](.*?)APPEND\s+\w+\s+TO\s+\w+',
            code, re.I | re.S):
        seg = m.group(3) or ""
        txt = re.search(r'(\w+)-seltext_m\s*=\s*[\'"]([^\'"]+)[\'"]', seg, re.I)
        cols.append({"field": m.group(2), "title": txt.group(2) if txt else ""})
    # 备选写法：gs_fc-fieldname / gs_fc-seltext_l / 直接 APPEND 到表（无 TO）
    if not cols:
        for m in re.finditer(
                r'(?:-fieldname\s*=\s*[\'"]([^\'"]+)[\'"])', code, re.I):
            cols.append({"field": m.group(1), "title": ""})
    out["alv_columns"] = cols

    # 3) ALV 输出结构
    struct = re.search(r'BEGIN OF (\w+),(.*?)END OF \1', code, re.I | re.S)
    if struct:
        fields = re.findall(r'(\w+)\s+TYPE\s+([\w\-]+)', struct.group(2))
        out["out_struct"] = struct.group(1)
        out["out_fields"] = fields

    # 4) 涉及的表（SELECT ... FROM / JOIN）
    tables = set()
    for m in re.finditer(r'\bFROM\s+([\w~]+)', code, re.I):
        t = m.group(1).split("~")[-1].upper()
        if len(t) > 2 and t not in ("TABLE",):
            tables.add(t)
    for m in re.finditer(r'\bJOIN\s+([\w~]+)', code, re.I):
        tables.add(m.group(1).split("~")[-1].upper())
    out["tables"] = sorted(tables)

    # 5) FORM 拆分
    out["forms"] = re.findall(r'\bFORM\s+(\w+)', code, re.I)

    # 6) 调用的函数
    funcs = re.findall(r"CALL\s+FUNCTION\s+['\"]([^'\"]+)['\"]", code, re.I)
    out["functions"] = sorted(set(funcs))

    # 7) 特性取值（CABN/ATNAM）
    chars = re.findall(r'atnam\s*=\s*[\'"]([^\'"]+)[\'"]', code, re.I)
    out["characteristics"] = sorted(set(chars))

    # 8) 用的 include / 类
    out["includes"] = re.findall(r'\bINCLUDE\s+(\w+)', code, re.I)

    return out


def to_markdown(name: str, d: dict, code: str) -> str:
    L = []
    L.append(f"# 程序结构分析：{name}\n")
    L.append(f"源码行数：{len(code.splitlines())}\n")

    L.append("## 选择屏幕\n")
    if d["selection"]:
        L.append("| 字段 | 类型 | 参照 | 必填 | 默认值 |")
        L.append("| --- | --- | --- | --- | --- |")
        for s in d["selection"]:
            L.append(f"| {s['name']} | {s['kind']} | {s['ref']} | "
                     f"{'是' if s['obligatory'] else '否'} | {s['default'] or '-'} |")
    else:
        L.append("（无选择屏幕参数）")
    L.append("")

    L.append("## ALV 输出列\n")
    if d["alv_columns"]:
        L.append("| 列标题 | 字段名 |")
        L.append("| --- | --- |")
        for c in d["alv_columns"]:
            L.append(f"| {c['title']} | {c['field']} |")
    else:
        L.append("（未检测到 ALV fieldcat）")
    L.append("")

    if d.get("out_fields"):
        L.append("## 输出结构字段\n")
        L.append(f"结构名：`{d['out_struct']}`\n")
        L.append("| 字段 | 类型 |")
        L.append("| --- | --- |")
        for f, t in d["out_fields"]:
            L.append(f"| {f} | {t} |")
        L.append("")

    L.append("## 涉及的数据表\n")
    L.append(", ".join(d["tables"]) if d["tables"] else "（未检测到）")
    L.append("")

    L.append("## FORM 拆分\n")
    L.append(", ".join(d["forms"]) if d["forms"] else "（无 FORM，可能全部在主线）")
    L.append("")

    L.append("## 调用的函数\n")
    L.append(", ".join(f"`{f}`" for f in d["functions"]) if d["functions"] else "（未调用函数）")
    L.append("")

    L.append("## 使用的特性（200 特性）\n")
    L.append(", ".join(d["characteristics"]) if d["characteristics"] else "（未取特性）")
    L.append("")

    if d["includes"]:
        L.append("## INCLUDE\n")
        L.append(", ".join(d["includes"]))
        L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="分析 ABAP 程序结构，为生成开发文档做准备")
    ap.add_argument("program", nargs="?", help="程序名，如 ZRPT_XXX")
    ap.add_argument("--file", help="本地源码文件（不给程序名时用）")
    ap.add_argument("--out", help="结果写文件")
    a = ap.parse_args()

    if a.file:
        code = open(a.file, encoding="utf-8", errors="replace").read()
        name = os.path.splitext(os.path.basename(a.file))[0].upper()
    elif a.program:
        code = read_program(a.program)
        name = a.program.upper()
    else:
        ap.error("必须给程序名或 --file")

    d = analyze(code)
    md = to_markdown(name, d, code)
    if a.out:
        with open(a.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(md)
        print(f"✅ 分析完成 → {a.out}")
    else:
        print(md)
    # 控制台给个摘要，方便快速判断
    print(f"\n摘要：选择屏幕 {len(d['selection'])} 项，ALV {len(d['alv_columns'])} 列，"
          f"表 {len(d['tables'])} 个，FORM {len(d['forms'])} 个，"
          f"函数 {len(d['functions'])} 个，特性 {len(d['characteristics'])} 个", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
