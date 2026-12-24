#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
SAP 连接凭证统一加载器（安全版）

凭证绝不写在 skill 代码里。加载顺序：
  1. 环境变量：SAP_ASHOST / SAP_CLIENT / SAP_PORT / SAP_USER / SAP_PASSWORD / SAP_SYSNR / SAP_SSL
  2. 用户目录配置文件：%USERPROFILE%\.sapdev\config.json（skill 目录之外，不随 skill 发布）
  3. 都没有 → 抛错并给出配置指引

config.json 格式（自己建，别提交到任何仓库/压缩包）：
{
  "ashost": "10.x.x.x",
  "client": "300",
  "port": "8000",
  "user": "youruser",
  "password": "yourpass",
  "sysnr": "00",
  "ssl": "no",
  "system_type": "dev"
}

system_type（重要，生产写保护）：
  - "dev" / "qas"  → 正常读写
  - "prd"          → 生产系统：一切写操作（push/delete/create）被硬拦，
                     除非显式传 --allow-prd。把"绝不碰生产"从口头变成代码强制。
  - 缺省按 "dev" 处理（只读探测类操作不受影响）。

安全红线：
  - skill 的任何脚本、文档、打包件里不得出现真实 host/user/password
  - 打包发布前 grep 检查：password、ashost 值必须来自本文件或环境变量
  - 生产系统（system_type=prd）默认禁止写，防手滑
"""

import json
import os
from pathlib import Path

CFG_FILE = Path(os.environ.get("SAP_CONFIG_FILE", str(Path.home() / ".sapdev" / "config.json")))

_DEFAULTS = {
    "ashost": os.environ.get("SAP_ASHOST", ""),
    "client": os.environ.get("SAP_CLIENT", ""),
    "port": os.environ.get("SAP_PORT", "8000"),
    "user": os.environ.get("SAP_USER", ""),
    "password": os.environ.get("SAP_PASSWORD", ""),
    "sysnr": os.environ.get("SAP_SYSNR", "00"),
    "ssl": os.environ.get("SAP_SSL", "no"),
    "scheme": os.environ.get("SAP_SCHEME", "http"),
    "lang": os.environ.get("SAP_LANG", "ZH"),
    "system_type": os.environ.get("SAP_SYSTEM_TYPE", "dev"),
}


def guard_write(cfg: dict, allow_prd: bool = False) -> None:
    """生产环境写保护闸门。system_type=prd 且未显式 allow_prd 时拒绝一切写操作。
    写操作 = push / delete / create / activate / bp-set 等改系统的动作。
    只读探测（read / run / atc / clean 预览）不受影响，正常放行。

    --allow-prd 只在用户明确、知情要求动生产时才用：必须是用户亲口要求，
    AI 不能自行加这个参数。即便如此，生产变更仍优先走正式传输请求。"""
    st = str(cfg.get("system_type", "dev")).lower()
    if st == "prd" and not allow_prd:
        raise SystemExit(
            "🛑 生产系统写保护：当前 system_type=prd，已拒绝写操作。\n"
            "   这是防止误改生产的硬闸门。确实要在生产写，必须用户明确授权、\n"
            "   主动要求加 --allow-prd（AI 不得自行添加）；生产变更优先走正式传输请求。\n"
            f"   系统：{cfg.get('ashost')} client={cfg.get('client')}"
        )


def load() -> dict:
    """返回完整连接配置 dict；缺关键字段时抛 SystemExit 并给指引。"""
    cfg = dict(_DEFAULTS)
    if CFG_FILE.exists():
        try:
            with open(CFG_FILE, "r", encoding="utf-8") as f:
                file_cfg = json.load(f)
            for k, v in file_cfg.items():
                if v:
                    cfg[k] = v
        except Exception as e:
            raise SystemExit(f"读取 {CFG_FILE} 失败：{e}")
    missing = [k for k in ("ashost", "client", "user", "password") if not cfg.get(k)]
    if missing:
        raise SystemExit(
            f"❌ 缺少 SAP 连接配置：{', '.join(missing)}\n"
            f"   方式一：设环境变量 SAP_ASHOST / SAP_CLIENT / SAP_USER / SAP_PASSWORD\n"
            f"   方式二：创建 {CFG_FILE}，格式见 scripts/sap_config.py 顶部注释\n"
            f"   （凭证只放本机用户目录，不进 skill、不进仓库、不进压缩包）"
        )
    return cfg


if __name__ == "__main__":
    # 自测：python sap_config.py 打印脱敏后的配置
    c = load()
    masked = dict(c)
    masked["password"] = "***" if c["password"] else "(空)"
    masked["user"] = c["user"][:2] + "***" if c["user"] else "(空)"
    masked["ashost"] = c["ashost"][:4] + "***" if c["ashost"] else "(空)"
    print(json.dumps(masked, indent=2, ensure_ascii=False))
    print(f"配置文件位置：{CFG_FILE}（{'存在' if CFG_FILE.exists() else '不存在'}）")
