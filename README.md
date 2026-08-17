# foundry-usage

`foundry-usage` 是一个面向 Azure AI Foundry / Azure OpenAI 排障与用量核对的命令行工具，支持 Ubuntu 和 Windows。它不要求打开 Azure Portal，也不依赖 Diagnostic Settings，即可通过 Azure Monitor REST API 导出请求、状态码、输入/输出 Token、缓存 Token、延迟、可用率和容量等账户当前支持的指标。

工具还可选接入 QuantumNous/New API 管理员日志，将 New API 与 Azure 指标按 UTC 分钟对齐，帮助定位平台统计、折扣计价和 Azure 用量之间的差异。

## 快速开始

运行条件：Python 3.10 或更高版本。执行身份至少需要目标资源的 Azure Monitor 指标读取权限，推荐内置角色 `Monitoring Reader`。

### Ubuntu / Debian

```bash
chmod +x foundry-usage
./foundry-usage
```

### Windows CMD

```cmd
foundry-usage.cmd
```

首次运行时，启动器会检查 Azure CLI。若没有安装，会先询问 `[y/N]`：Ubuntu/Debian 使用微软安装脚本，Windows 使用 `winget`。Windows 安装完成后若 PATH 尚未刷新，请关闭当前 CMD、重新打开后再运行。

应用会检查 Azure CLI 的登录缓存。第一次通常显示设备码并要求在浏览器登录；以后会复用缓存身份。随后按编号选择有权限的订阅和 Foundry/Azure OpenAI 账户。不会把访问令牌写入报告。

## 查询时间

不带时间参数时，默认查询最近 720 小时，也就是固定 30 天：

```bash
./foundry-usage
```

Windows 将示例中的 `./foundry-usage` 换成 `foundry-usage.cmd` 即可。

查询最近 1 天或 7 天：

```bash
./foundry-usage --time 24
./foundry-usage --time 168
```

查询精确 UTC 时间段：

```bash
./foundry-usage --start 2026-08-01T00:00:00Z --end 2026-08-08T00:00:00Z
```

`--time` 不能与 `--start/--end` 同时使用，开始和结束时间必须成对提供。Azure Monitor 大多数平台指标通常保留 93 天；查询更早的时间可能没有数据。

## 指标颗粒度

- 请求、状态码、Token、缓存 Token：`PT1M`，每分钟一个桶，用于观察实际 RPM、输入 TPM、输出 TPM 和总 TPM。
- 延迟、可用率、容量及其他辅助指标：`PT1H`，降低一个月查询的体量。
- 长时间的分钟查询会自动拆成不超过 7 天的小段，再合并到同一份报告。

这里的 TPM/RPM 是 Azure Monitor 记录的实际用量，不是部署配额，也不是必然触发限流的阈值。没有 Diagnostic Settings 时，Azure 指标是聚合数据，不能还原单次请求 ID、Prompt、Response 或完整错误正文。

## 对接 New API

将 New API 管理员访问令牌放在临时环境变量中，不要写入参数、配置文件或报告。

Ubuntu：

```bash
read -r -s -p "New API admin token: " NEW_API_ACCESS_TOKEN
echo
export NEW_API_ACCESS_TOKEN
./foundry-usage --new-api-url https://newapi.example.com
unset NEW_API_ACCESS_TOKEN
```

Windows CMD：

```cmd
set /p NEW_API_ACCESS_TOKEN=New API admin token:
foundry-usage.cmd --new-api-url https://newapi.example.com
set NEW_API_ACCESS_TOKEN=
```

如果旧版 New API 还要求管理员用户 ID，可临时设置 `NEW_API_USER_ID`。工具使用管理员 `/api/log/` 接口分页拉取消费和错误日志，兼容当前 `2=消费、4=系统、5=错误` 以及旧版带状态码的 type 4 错误记录。

导出时保留时间、请求 ID、模型、输入/输出/缓存 Token、渠道、耗时、HTTP 状态码和 quota 等对账字段；不会保存完整日志正文、用户名、IP、令牌名或管理员访问令牌。New API 拉取失败不会删除已经生成的 Azure 报告。

## 输出内容

每次运行创建独立的 `report-<UTC时间>/` 目录。结束时终端会打印文件、颗粒度、行数、主要字段和用途。建议先看 `REPORT_README.txt`，再按下面顺序排查：

| 文件 | 颗粒度 | 主要用途 |
|---|---|---|
| `foundry_usage_reconciliation.xlsx` | 汇总 + `PT1M` | 面向客户的用量核对工作簿，包含总览、分钟差异、Azure 用量和状态明细 |
| `usage_by_minute.csv` | `PT1M` | 每分钟 RPM、成功/429/4xx/5xx、输入/输出/总 TPM、缓存 TPM |
| `summary.csv` | 查询窗口汇总 | 按指标和维度汇总请求、Token、延迟等结果 |
| `requests_by_status.csv` | `PT1M` | 按 HTTP 状态和模型/部署分析失败请求 |
| `token_usage.csv` | `PT1M` | Azure 返回的各类 Token 指标明细 |
| `latency_capacity.csv` | `PT1H` | 延迟、吞吐、PTU 利用率、可用率和缓存命中率等辅助指标 |
| `content_safety.csv` | `PT1H` | 内容安全拒绝、检测和安全检查量等指标 |
| `new_api_logs.csv` | 单条 New API 日志 | 经过隐私收敛的 New API 对账字段；仅配置 New API 时生成 |
| `new_api_azure_comparison.csv` | `PT1M` | New API 与 Azure 每分钟 Request/Token 差异；仅配置 New API 时生成 |
| `new_api_field_mapping.csv` | 字段映射 | 解释 New API 源字段、报告字段与比较字段 |
| `metric_inventory.csv` | 指标清单 | 支持的指标、实际查询颗粒度、分片数、采集状态和空数据原因 |
| `all_metrics.csv` | 混合 | 所有标准化 Azure 指标数据点，便于二次分析 |
| `raw/` | 原始响应 | 已移除凭据和资源标识的 Azure Monitor JSON |
| `run_info.json` | 运行元数据 | 精确 UTC 窗口、颗粒度、分片、重试、告警和采集状态 |
| `report_manifest.json` | 报告清单 | 报告文件说明与 New API 采集状态 |

Excel 工作簿固定包含五张表：

- `核对总览`：查询窗口、Azure/New API 请求与 Token 汇总、差异及错误状态。
- `分钟对账`：从 `new_api_azure_comparison.csv` 读取每分钟差异；未配置 New API 时显示说明，不伪造空值。
- `Azure分钟用量`：从 `usage_by_minute.csv` 读取每分钟 RPM、TPM、缓存和错误状态。
- `请求状态`：从 `requests_by_status.csv` 读取 Azure 返回的状态与可用维度，敏感标识字段不会复制到工作簿。
- `字段说明`：解释来源、`PT1M`/`PT1H`、匹配规则、账单边界和诊断日志路线。

Excel 达到行数上限时只截断工作簿中的对应明细，并在第 2 行提示；同目录完整 CSV 不会被截断。平台指标适合排障和口径核对，但不是 Azure 最终账单，也不是客户 7 折金额。不要把名称不同的 Token 指标全部直接相加：同一流量可能同时出现在不同指标族或计量口径中。

## 项目结构

```text
foundry-usage                  Ubuntu/Debian 启动器
foundry-usage.cmd              Windows CMD 启动器
foundry_usage.py               交互、Azure CLI 登录、资源选择、New API 对接和报告说明
excel_report.py                从脱敏 CSV 生成跨平台 Excel 用量核对工作簿
azure_foundry_metrics_audit.py Azure Monitor 指标发现、分片采集、标准化和 CSV 输出
config.example.json            底层采集器示例配置
run-audit.sh                   底层/兼容入口
tests/                         时间窗口、字段映射、采集、隐私和打包测试
```

## 二次开发

- 在 `azure_foundry_metrics_audit.py` 的指标分类与摘要逻辑中扩展新的 Azure Monitor 指标。
- 在 `foundry_usage.py` 的 New API 规范化、字段映射和比较逻辑中适配其他 New API 版本。
- 在 `excel_report.py` 中扩展展示表、公式和样式；不要在此层引入账单金额假设。
- 新增输出文件时，同时更新报告描述、终端输出表和测试，确保客户知道字段与颗粒度。
- 保持敏感字段最小化：不要把 Azure access token、New API 管理员令牌、Prompt、Response、用户名或 IP 写入报告。

运行测试：

```bash
python -m pytest tests -q
```

## Roadmap

- 可选导出 Azure Diagnostic Settings / Log Analytics 日志，用于有诊断配置环境的单请求级排查。
- 增加非交互式定时运行方式，同时继续使用最小权限和安全的身份缓存。
- 增加账单/价目表导入后的独立费用核对层；不会把指标估算伪装成 Azure 发票。

## 参考资料

- [Azure OpenAI 监控指标参考](https://learn.microsoft.com/en-us/azure/ai-services/openai/monitor-openai-reference)
- [Azure OpenAI 延迟与吞吐说明](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/latency)
- [Azure Monitor Metrics REST API](https://learn.microsoft.com/en-us/rest/api/monitor/metrics/list?view=rest-monitor-2023-10-01)
- [Azure Monitor 指标保留期](https://learn.microsoft.com/en-us/azure/azure-monitor/metrics/data-platform-metrics)
- [New API 日志数据结构](https://github.com/QuantumNous/new-api/blob/main/model/log.go)
- [New API 管理员日志接口](https://github.com/QuantumNous/new-api-docs/blob/main/docs/api/fei-log.md)
