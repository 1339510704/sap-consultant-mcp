# SAP Consultant Workshop — MCP Server

> 把 SAP 顾问工坊的 ABAP 开发、分析、测试、取数能力封装成 **22 个 MCP 工具**，
> 让 AI 助手直连 SAP：读源码、写代码、激活、跑报表、跑单测、跑 ATC、查表。
>
> **An MCP server that gives AI assistants real SAP ABAP development capabilities**
> — read / write / activate programs, run reports and ALV, ABAP Unit, ATC checks,
> OpenSQL queries, breakpoints and transport requests.

<p>
  <img alt="Python" src="https://img.shields.io/badge/python-3.9%2B-3776AB?logo=python&logoColor=white">
  <img alt="MCP" src="https://img.shields.io/badge/protocol-MCP-6E56CF">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="Secrets" src="https://img.shields.io/badge/secrets-none%20in%20repo-brightgreen">
</p>

---

## 它解决什么问题

SAP 顾问日常的循环是：**读程序 → 改逻辑 → 激活 → 跑一遍看数 → 查表验证**。
这一步一步都要开 SAP GUI、点菜单、翻屏幕。本仓库把这条链路搬到命令行和 MCP，
AI 助手可以直接完成整套动作，人只做判断。

- 不用 SAP GUI，命令行直连，能跑在云服务器 / 无桌面环境
- 生产环境**代码级写保护**：`system_type=prd` 时写操作硬拦
- 凭证不进代码、不进仓库、不进压缩包

## 前置条件

| 依赖 | 用途 | 是否必须 |
|---|---|---|
| **SAP 连接配置** | 环境变量或 `~/.sapdev/config.json` | ✅ 必须 |
| [sapcli](https://github.com/jfilak/sapcli) | SAP ADT 命令行（Python，Apache-2.0） | ✅ 必须 |
| [abap-cleaner](https://github.com/SAP/abap-cleaner) | ABAP 代码格式化 | ⬜ 可选 |
| `mcp>=2.0.0` | MCP 服务端框架 | ✅ 必须 |

### 1. SAP 连接配置

**方式一：环境变量**

```powershell
$env:SAP_ASHOST   = "your-sap-host"      # 主机名或 IP
$env:SAP_CLIENT   = "100"                # 客户端
$env:SAP_USER     = "your-user"
$env:SAP_PASSWORD = "your-password"
$env:SAP_PORT     = "8000"               # 可选
$env:SAP_SYSNR    = "00"                 # 可选
$env:SAP_SSL      = "no"                 # 可选
$env:SAP_LANG     = "ZH"                 # 可选
$env:SAP_SYSTEM_TYPE = "dev"             # dev / qas / prd
```

**方式二：用户目录配置文件**（推荐，不随仓库走）

```powershell
mkdir "$env:USERPROFILE\.sapdev" -Force
copy config.example.json "$env:USERPROFILE\.sapdev\config.json"
# 然后编辑 config.json 填入真实值
```

完整字段见 [`config.example.json`](config.example.json)。

### 2. 安装 sapcli

```bash
pip install --user https://github.com/jfilak/sapcli/archive/refs/heads/master.zip
# 或自定义位置后设 SAPCLI_PATH
```

### 3. abap-cleaner（可选）

下载 [SAP/abap-cleaner](https://github.com/SAP/abap-cleaner) stand-alone 版解压，
设 `ABAP_CLEANER_HOME` 指向解压目录（内含 `abap-cleanerc.exe`）。

### 4. 安装本服务

```bash
pip install -r requirements.txt
```

## 接入 MCP 客户端

在客户端的 MCP 配置里加一条（路径换成你的实际路径）：

```json
{
  "mcpServers": {
    "sap-consultant": {
      "command": "python",
      "args": ["E:/path/to/sap-consultant-mcp/mcp_server.py"],
      "env": {
        "SAP_ASHOST": "your-sap-host",
        "SAP_CLIENT": "100",
        "SAP_USER": "your-user",
        "SAP_PASSWORD": "your-password",
        "SAP_SYSTEM_TYPE": "dev"
      }
    }
  }
}
```

> 环境变量可以省略，服务会回退去读 `~/.sapdev/config.json`。
> 凭证放在 MCP 客户端配置里而不是环境变量里也行，但**不要提交那份配置**。

启动：

```bash
python mcp_server.py
```

服务通过 stdio 走 newline-delimited JSON-RPC 通信。

## 提供的 22 个工具

### 连接与配置
| 工具 | 说明 |
|---|---|
| `sap_connection_status` | 连接测试与诊断 |
| `sap_config_info` | 显示脱敏后的连接信息 |

### 程序操作
| 工具 | 说明 |
|---|---|
| `sap_read_program` | 读取程序源码 |
| `sap_create_program` | 创建临时程序 |
| `sap_write_program` | 写入源码（可选激活） |
| `sap_activate_program` | 激活程序 |
| `sap_delete_program` | 删除程序 |

### 执行与分析
| 工具 | 说明 |
|---|---|
| `sap_run_report` | 运行报表（支持 ALV） |
| `sap_run_abap` | 执行 ABAP 片段，返回结构化值（ExecuteABAP） |
| `sap_analyze_program` | 程序结构分析（选择屏幕 / ALV 列 / 表 / FORM / 函数） |
| `sap_clean_code` | abap-cleaner 代码格式化 |

### 测试与质量
| 工具 | 说明 |
|---|---|
| `sap_aunit` | ABAP Unit 单元测试 |
| `sap_atc` | ATC 静态检查 |
| `sap_pipeline` | 完整流水线：read / clean / push / run / atc / frag |

### 数据查询
| 工具 | 说明 |
|---|---|
| `sap_query` | OpenSQL 表查询（支持 JOIN） |
| `sap_list_tables` | 数据字典表清单查询 |
| `sap_where_used` | 对象使用位置查询 |

### 调试
| 工具 | 说明 |
|---|---|
| `sap_set_breakpoint` | 设置外部断点 |
| `sap_list_breakpoints` | 列出断点 |
| `sap_clear_breakpoints` | 清空断点 |

### 传输请求
| 工具 | 说明 |
|---|---|
| `sap_create_transport` | 创建传输请求 |
| `sap_delete_transport` | 删除空请求 |

## 命令行也能直接用

不接 MCP 也能当命令行工具跑：

```bash
# 读源码 / 清理 / 写回激活 / 运行 / ATC
python scripts/abap_pipeline.py read  ZRPT_XXX
python scripts/abap_pipeline.py clean ZRPT_XXX
python scripts/abap_pipeline.py push  ZRPT_XXX
python scripts/abap_pipeline.py run   ZRPT_XXX
python scripts/abap_pipeline.py atc   ZRPT_XXX

# 程序结构分析，产出 digest.md
python scripts/sap_analyze.py ZRPT_XXX --out digest.md

# ADT 兜底：sapcli 搞不定的场景
python scripts/adt_run.py abap "<ABAP代码>"
python scripts/adt_run.py exec "<ABAP代码>"
```

## 项目结构

```
sap-consultant-mcp/
├── mcp_server.py              # MCP 服务端（22 个工具）
├── requirements.txt
├── config.example.json        # 连接配置模板（占位符，无真实值）
├── scripts/
│   ├── sap_config.py          # 凭证加载 + 生产写保护闸门
│   ├── abap_pipeline.py       # 读→清理→写回→激活→运行/ATC 流水线
│   ├── adt_run.py             # ADT 裸连兜底（锁 / CSRF / ExecuteABAP）
│   ├── sap_analyze.py         # 程序结构分析
│   └── check_secrets.py       # 发布前凭证自检
├── SECURITY.md
├── LICENSE                    # MIT
└── .github/workflows/ci.yml   # 凭证自检 + 语法编译
```

## 安全设计

三层防护，从松到紧：

1. **凭证不落代码** — 只从环境变量 / `~/.sapdev/config.json` 读，仓库里只有占位模板。
2. **生产写保护** — `system_type=prd` 时 `guard_write()` 硬拦所有写操作，
   必须显式 `--allow-prd` 才放行，且该参数只能由人加，AI 不得自行添加。
3. **提交前自检** — `scripts/check_secrets.py` + CI 每次 push 都扫一遍硬编码凭证。

详见 [SECURITY.md](SECURITY.md)。

> ⚠️ 连生产时，**账号本身只给只读权限**。代码闸门防手滑，权限防事故。

## 已知限制

- `sapcli` 对部分 ALV 报表输出受限；`exec` + `SUBMIT` 可能报 `CNTL_ERROR`，
  需要走 `run` 而不是自己拼 `SUBMIT`。
- 取 ALV 列不要按位置猜，先查 `DD03L` 拿字段顺序。
- Windows 上 `python` 若是 Microsoft Store 的占位程序（退出码 9009），
  请改用 `py -3`。

## 贡献

欢迎 Issue / PR。提交前请跑一遍：

```bash
python scripts/check_secrets.py --all
python -m compileall -q mcp_server.py scripts/
```

## License

[MIT](LICENSE)
