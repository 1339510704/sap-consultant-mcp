# 安全说明

## 本仓库不含任何凭证

所有脚本都从 **环境变量** 或 **仓库之外的** `%USERPROFILE%\.sapdev\config.json`
读取 SAP 连接参数。仓库里只有 `config.example.json` 这种占位模板。

发布前已用 `scripts/check_secrets.py` 全量扫描：未发现密码、Token、内网 IP、
个人邮箱、私钥或连接串。

## 你自己的凭证怎么放

1. 复制模板到用户目录（**不要**放进仓库）：

   ```powershell
   mkdir "$env:USERPROFILE\.sapdev" -Force
   copy config.example.json "$env:USERPROFILE\.sapdev\config.json"
   ```

2. 编辑 `config.json` 填真实值；或者改用环境变量：

   ```powershell
   $env:SAP_ASHOST   = "your-sap-host"
   $env:SAP_CLIENT   = "100"
   $env:SAP_USER     = "your-user"
   $env:SAP_PASSWORD = "your-password"
   ```

3. `.gitignore` 已把 `config.json`、`.env`、`*.pem`、`*.key` 等排除。

## 提交前自检

```bash
python scripts/check_secrets.py          # 扫 git 已跟踪的文件
python scripts/check_secrets.py --all    # 连未跟踪的也扫
```

退出码 `1` 表示发现疑似凭证，CI 也会在每次 push 时跑这一步。

## 生产环境保护

`system_type=prd` 时，`scripts/sap_config.py` 的 `guard_write()` 会**硬拦**
一切写操作（写入 / 激活 / 删除 / 建传输），除非调用方显式传 `--allow-prd`。
这是代码级闸门，不依赖人的自觉。

> 仍然建议：连生产的账号只给**只读**权限。代码闸门防手滑，权限防事故。

## 报告漏洞

如果发现安全问题，请开一个 Issue（不要贴真实凭证），或直接联系维护者。
