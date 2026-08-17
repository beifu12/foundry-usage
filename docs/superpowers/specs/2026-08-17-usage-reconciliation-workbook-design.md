# Usage Reconciliation Workbook Design

## Goal

Generate a customer-readable Excel workbook named
`foundry_usage_reconciliation.xlsx` in every `foundry-usage` report directory.
The workbook summarizes the existing Azure Monitor and optional New API usage
evidence without replacing the CSV files or representing metric estimates as
Azure invoice amounts.

The supplied `azure_账单明细参考.xlsx` is a visual and structural reference only.
No subscription identifier, customer name, product amount, price, or other
source value from that workbook is copied into the project or generated files.

## Scope and Boundaries

- The workbook is generated after the existing CSV reports are complete.
- It supports Ubuntu and Windows through the same Python application.
- It compares requests, status classes, input/output/total tokens, cache-token
  categories, and minute-level TPM/RPM.
- It does not import Azure Cost Details, calculate a 70% customer price, or
  reconcile currency charges in this release.
- Existing CSV and sanitized JSON files remain the complete machine-readable
  evidence. The workbook is a presentation and review layer.
- Missing New API configuration does not prevent workbook generation. Azure
  sheets remain populated and New API comparison areas state `Not configured`.
- Diagnostic Settings are not required. The workbook does not add per-request
  Azure prompts, responses, or error bodies.

## Workbook Structure

### 1. 核对总览

This is the opening sheet and contains:

- report UTC start and end times;
- Azure account name and New API collection status;
- Azure and New API request totals;
- Azure and New API input, output, total, cache-read, generic cache-write,
  five-minute cache-write, and one-hour cache-write token totals;
- request/token differences and guarded difference percentages;
- Azure success, 429, other 4xx, 5xx, and unclassified request totals;
- concise exception notes, including unmatched or ambiguous comparison rows;
- a visible boundary note that the workbook is usage reconciliation rather
  than an Azure invoice or customer-discount calculation.

Summary values are formulas that reference the data sheets. Difference values
are formulas, and percentage formulas return blank when the comparison base is
zero. No monetary assumptions are embedded in formulas.

### 2. 分钟对账

Source: `new_api_azure_comparison.csv` when present.

Columns retain the existing comparison model: UTC minute, match status and
basis, Azure family/deployment/model, New API model, both request totals,
input/output/total/cache token totals, and New-minus-Azure differences.

Rows with an unmatched or ambiguous status, nonzero request difference, or
nonzero token difference receive conditional warning formatting. The table
keeps filters, frozen headers, typed numbers, and the original CSV row order.
If New API is not configured, the sheet contains an explanatory status panel
instead of a fabricated empty comparison.

### 3. Azure分钟用量

Source: `usage_by_minute.csv`.

Columns include UTC minute, metric family, deployment, model, version, region,
RPM, successful requests, 429/4xx/5xx/unclassified requests, input/output/total
and active TPM, cache TPM categories, audio TPM, and source metrics.

The header is frozen and filterable. Status and TPM fields use integer number
formats. 429 and 5xx values greater than zero receive warning formatting.

### 4. 请求状态

Source: `requests_by_status.csv`.

The sheet retains the normalized metric fields plus returned dimensions such
as deployment, model, API, operation, status code, stream type, service tier,
and spillover when present. It is intended for drilling down from a minute or
summary difference without requiring the raw JSON files.

### 5. 字段说明

This sheet documents:

- each worksheet and its source CSV;
- `PT1M` usage and `PT1H` auxiliary grains;
- the difference between observed TPM/RPM, quota, and throttling;
- matching precedence: deployment first, model fallback second;
- separated Azure OpenAI and generic Models metric families;
- separated cache-read and cache-write categories;
- the boundary between platform metrics and Azure billing;
- the future Cost Details and Diagnostic Settings roadmap;
- the locations of the complete CSV and sanitized raw outputs.

## Visual Design

The workbook follows the supplied reference workbook's visual language:

- dark blue (`#2F5496`) table headers with white bold text;
- light blue (`#D6E4F0`) total and KPI areas;
- pale yellow comparison and explanatory panels;
- red font/fill for material differences and error indicators;
- Microsoft YaHei for Chinese-facing text and a readable neutral fallback;
- explicit number formats, modest borders, frozen panes, filters, and hidden
  gridlines where styled ranges provide sufficient structure.

The design does not add decorative charts. The workbook prioritizes auditability
and scanability over dashboard decoration.

## Architecture

Add a bounded module, `excel_report.py`, responsible only for reading generated
report CSV/JSON files and writing the workbook. `foundry_usage.py` calls it after
report guidance is finalized, then includes the workbook in the terminal output
table and `report_manifest.json`.

The project adds `openpyxl>=3.1,<4` as a runtime dependency. It is cross-platform
and does not require a locally installed Microsoft Excel application. Workbook
calculation mode is set to automatic so formulas recalculate when opened.

The writer accepts a report-directory path and does not receive credentials,
Azure access tokens, or New API administrator tokens. It only reads the already
sanitized report artifacts.

## Size and Failure Handling

- Excel's row limit is enforced before writing any sheet.
- If a source exceeds the supported row count, the workbook contains the rows
  that fit, displays a visible truncation warning, and points to the complete
  CSV. The CSV is never truncated by the Excel layer.
- A missing optional CSV produces a documented status sheet or section.
- A missing required Azure CSV is reported in `diagnostics.txt`; the existing
  CSV report remains usable even if workbook creation fails.
- Workbook-generation failures do not delete or invalidate existing reports.

## Security and Privacy

- The workbook does not include Azure access tokens, New API administrator
  tokens, client secrets, prompts, responses, usernames, or IP addresses.
- Subscription and full resource identifiers remain excluded from customer
  presentation sheets.
- Request identifiers already present in detailed New API CSV files are not
  copied because request-level New API logs are outside this workbook's scope.
- Generated workbooks and report directories remain excluded from Git.

## Verification

Automated tests cover:

- workbook generation with and without New API data;
- expected sheet names and source-field coverage;
- formula-driven totals, differences, and zero-base guards;
- number formats, freeze panes, filters, and key reference colors;
- difference and error conditional formatting;
- row-limit and missing-file behavior;
- report manifest, terminal table, README, and package integration;
- absence of credentials and source-workbook identifiers.

Final verification generates a synthetic report, scans formulas for errors,
checks representative totals against the CSV sources, renders every worksheet,
and performs a visual pass for clipping, unreadable columns, and broken layout.
