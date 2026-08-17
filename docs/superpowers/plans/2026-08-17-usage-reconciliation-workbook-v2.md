# Usage Reconciliation Workbook v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Release `foundry-usage` v2.0.0 with a customer-readable `foundry_usage_reconciliation.xlsx` generated beside every CSV report.

**Architecture:** Add a focused `excel_report.py` writer that consumes only the sanitized report directory, then call it from `foundry_usage.py` after Azure and optional New API CSVs exist. The CSV files remain the authoritative evidence; the workbook is a bounded presentation layer with formulas, warnings, and source guidance.

**Tech Stack:** Python 3.10+, `openpyxl>=3.1,<4` as explicitly approved in the accepted design for the cross-platform customer runtime, pytest, Azure Monitor report CSV/JSON, and `@oai/artifact-tool` for final workbook inspection/rendering.

## Global Constraints

- Generate `foundry_usage_reconciliation.xlsx` inside every report directory.
- Support Ubuntu and Windows without Microsoft Excel or COM automation.
- Use five sheets in this order: `核对总览`, `分钟对账`, `Azure分钟用量`, `请求状态`, `字段说明`.
- Keep Azure OpenAI and Models metric families separate.
- Keep cache-read, generic cache-write, five-minute cache-write, and one-hour cache-write values separate.
- Do not calculate Azure invoice amounts, 70% customer pricing, currency charges, or discounts.
- Do not include credentials, access tokens, prompts, responses, usernames, IP addresses, subscription IDs, full resource IDs, or New API request IDs.
- Preserve complete CSV output when an Excel sheet reaches its row limit; expose a visible truncation warning in the workbook.
- Workbook failure must be appended to `diagnostics.txt` without invalidating the CSV report.
- Keep generated report directories, workbooks, virtual environments, and rendered QA images out of Git.

---

### Task 1: Define workbook behavior with failing tests

**Files:**
- Create: `tests/test_excel_report.py`
- Modify: `requirements.txt`

**Interfaces:**
- Consumes: a report directory containing `usage_by_minute.csv`, `requests_by_status.csv`, optional `new_api_azure_comparison.csv`, and `run_info.json`.
- Produces: tests for `excel_report.write_usage_reconciliation_workbook(report_dir: str | Path, *, new_api_status: str, max_data_rows: int = 1_048_575) -> Path`.

- [ ] **Step 1: Add the runtime dependency and package-contract assertion**

Add exactly this dependency line to `requirements.txt`:

```text
openpyxl>=3.1,<4
```

Extend `test_customer_package_has_runner_docs_and_valid_example_config` in `tests/test_metrics_audit.py`:

```python
assert "openpyxl" in requirements
```

- [ ] **Step 2: Write a synthetic report fixture and failing workbook test**

Create `tests/test_excel_report.py` with a `write_csv` helper and a fixture that writes typed sample values for all three source CSVs and sanitized `run_info.json`. The first test must import `excel_report`, call `write_usage_reconciliation_workbook`, load it with `openpyxl.load_workbook(..., data_only=False)`, and assert:

```python
assert workbook.sheetnames == ["核对总览", "分钟对账", "Azure分钟用量", "请求状态", "字段说明"]
assert workbook["核对总览"]["A1"].value == "Foundry 用量核对总览"
assert workbook["核对总览"]["B8"].value == "=SUM('Azure分钟用量'!G:G)"
assert workbook["分钟对账"].freeze_panes == "A4"
assert workbook["Azure分钟用量"].freeze_panes == "A4"
assert workbook["请求状态"].freeze_panes == "A4"
assert workbook["Azure分钟用量"].auto_filter.ref is not None
assert workbook["请求状态"]["G4"].value == "time_utc"
assert workbook.calculation.fullCalcOnLoad is True
```

The fixture must use obviously synthetic identifiers such as `demo-deployment` and must not contain UUID-shaped strings.

- [ ] **Step 3: Run the focused test and verify RED**

Run:

```powershell
python -m pytest tests/test_excel_report.py -q
```

Expected: collection fails with `ModuleNotFoundError: No module named 'excel_report'`.

- [ ] **Step 4: Add failing tests for optional New API, warnings, and privacy**

Add tests that remove `new_api_azure_comparison.csv`, cap `max_data_rows=1`, and scan all workbook strings. Required assertions:

```python
assert workbook["分钟对账"]["A4"].value == "New API 未配置"
assert "完整 CSV" in workbook["Azure分钟用量"]["A2"].value
assert workbook["Azure分钟用量"].max_row == 5
assert "subscription" not in combined_text.lower()
assert "request_id" not in combined_text.lower()
assert "203.0.113.10" not in combined_text
```

Also assert that a request/status cell containing 429 uses a warning style and that the workbook contains conditional formatting on `分钟对账`.

- [ ] **Step 5: Run the focused test and verify RED for the intended missing behavior**

Run:

```powershell
python -m pytest tests/test_excel_report.py -q
```

Expected: collection still fails only because `excel_report` does not exist.

- [ ] **Step 6: Commit the test contract**

```powershell
git add requirements.txt tests/test_excel_report.py tests/test_metrics_audit.py
git commit -m "test: define reconciliation workbook contract"
```

---

### Task 2: Implement the focused workbook writer

**Files:**
- Create: `excel_report.py`
- Test: `tests/test_excel_report.py`

**Interfaces:**
- Consumes: `Path`-compatible report directory and a normalized New API status.
- Produces: `write_usage_reconciliation_workbook(report_dir, *, new_api_status, max_data_rows=1_048_575) -> Path` and constant `WORKBOOK_NAME = "foundry_usage_reconciliation.xlsx"`.

- [ ] **Step 1: Implement safe typed CSV loading**

Add these functions to `excel_report.py`:

```python
WORKBOOK_NAME = "foundry_usage_reconciliation.xlsx"

def _typed(value: str) -> str | int | float | None:
    if value == "":
        return None
    try:
        number = float(value)
    except ValueError:
        return value
    return int(number) if number.is_integer() else number

def _read_csv(path: Path) -> tuple[list[str], list[list[object]]]:
    if not path.is_file():
        return [], []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        rows = list(reader)
    if not rows:
        return [], []
    return rows[0], [[_typed(value) for value in row] for row in rows[1:]]
```

The module may read only these basenames: `usage_by_minute.csv`, `requests_by_status.csv`, `new_api_azure_comparison.csv`, and `run_info.json`.

- [ ] **Step 2: Implement reusable styling and tabular sheets**

Define constants `DARK_BLUE = "2F5496"`, `LIGHT_BLUE = "D6E4F0"`, `PALE_YELLOW = "FFF2CC"`, `WARNING_RED = "C00000"`, and helpers `_style_title`, `_style_header`, `_set_widths`, `_write_table_sheet`. `_write_table_sheet` must:

```python
worksheet.sheet_view.showGridLines = False
worksheet.freeze_panes = "A4"
worksheet.auto_filter.ref = f"A3:{get_column_letter(len(headers))}{3 + len(rows_to_write)}"
worksheet.row_dimensions[3].height = 34
```

It must place the title in row 1, an optional truncation/status message in row 2, headers in row 3, and typed data from row 4. Dates remain ISO UTC strings; counts use `#,##0` and fractional metric values use `#,##0.00`.

- [ ] **Step 3: Implement the five sheets and formulas**

Create sheets in the required order. The overview must place report metadata in rows 3-5 and KPI/formula rows beginning at row 8. Use explicit quoted cross-sheet formulas:

```python
overview["B8"] = "=SUM('Azure分钟用量'!G:G)"
overview["B9"] = "=SUM('分钟对账'!I:I)"
overview["B10"] = '=IF(OR(B9="",B8=""),"",B9-B8)'
overview["B11"] = '=IF(OR(B9="",B9=0),"",B10/B9)'
overview["B13"] = "=SUM('Azure分钟用量'!M:M)"
overview["B14"] = "=SUM('分钟对账'!M:M)"
overview["B15"] = '=IF(OR(B14="",B13=""),"",B14-B13)'
```

Repeat the same auditable pattern for output, total, cache-read, generic cache-write, five-minute cache-write, and one-hour cache-write fields. Add request-state formulas for success, 429, other 4xx, 5xx, and unclassified counts from `Azure分钟用量` columns H:L. Add a yellow boundary note stating that the workbook is not an Azure invoice or discount calculation.

For `分钟对账`, preserve the CSV column order and apply red conditional formatting to rows where `match_status` is not `matched` or any column ending in `_difference_new_minus_azure` is nonzero. If New API is not configured or the file is missing, write `New API 未配置` into A4 with a short explanation in A5 rather than generating comparison numbers.

For `Azure分钟用量`, preserve `usage_by_minute.csv` order and apply red warning fills to positive `request_429` and `request_5xx` cells. For `请求状态`, preserve all returned dimensions in their source order. For `字段说明`, write the five-sheet/source map, grain definitions, matching precedence, metric-family/cache separation, billing boundary, row-limit behavior, Diagnostic Settings roadmap, and full-CSV location.

- [ ] **Step 4: Implement row-limit behavior, automatic calculation, and atomic output**

Use `max_data_rows` only to limit workbook rows. Keep the CSV untouched. When truncation occurs, row 2 must state the original row count, written row count, and complete CSV filename. Configure:

```python
workbook.calculation.fullCalcOnLoad = True
workbook.calculation.forceFullCalc = True
workbook.calculation.calcMode = "auto"
```

Write to `foundry_usage_reconciliation.xlsx.tmp`, call `workbook.save(temp_path)`, then replace the final workbook with `temp_path.replace(output_path)` so a failed save does not leave a partial final file.

- [ ] **Step 5: Run workbook tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_excel_report.py -q
```

Expected: all workbook tests pass.

- [ ] **Step 6: Run the complete suite and commit**

Run:

```powershell
python -m pytest tests -q
```

Expected: zero failures.

```powershell
git add excel_report.py requirements.txt tests/test_excel_report.py tests/test_metrics_audit.py
git commit -m "feat: generate usage reconciliation workbook"
```

---

### Task 3: Integrate the workbook into reports and customer guidance

**Files:**
- Modify: `foundry_usage.py`
- Modify: `tests/test_foundry_usage.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: `excel_report.write_usage_reconciliation_workbook` after optional New API collection finishes.
- Produces: workbook entry in terminal output, `REPORT_README.txt`, and `report_manifest.json`; safe diagnostic on workbook failure.

- [ ] **Step 1: Add failing integration tests**

Extend `tests/test_foundry_usage.py` so `REPORT_DESCRIPTIONS` and `OUTPUT_TABLE_SPECS` must include:

```python
assert app.REPORT_DESCRIPTIONS["foundry_usage_reconciliation.xlsx"]
assert any(item[0] == "foundry_usage_reconciliation.xlsx" for item in app.OUTPUT_TABLE_SPECS)
```

Add a test that calls a new wrapper `generate_excel_report(report_dir, new_api_status=...)` with a monkeypatched writer that raises `OSError("synthetic failure")`, then asserts `diagnostics.txt` contains a sanitized Excel warning and the wrapper returns `None`.

Extend README assertions with:

```python
assert "foundry_usage_reconciliation.xlsx" in readme
assert "核对总览" in readme
assert "分钟对账" in readme
assert "不是 Azure 最终账单" in readme
```

- [ ] **Step 2: Run the integration tests and verify RED**

Run:

```powershell
python -m pytest tests/test_foundry_usage.py -q
```

Expected: failures identify the missing wrapper, output description, and README content.

- [ ] **Step 3: Add safe workbook orchestration**

Import `excel_report` and add:

```python
def generate_excel_report(report_dir: str | Path, *, new_api_status: str) -> Path | None:
    directory = Path(report_dir)
    try:
        return excel_report.write_usage_reconciliation_workbook(
            directory, new_api_status=new_api_status
        )
    except Exception as exc:
        _append_report_diagnostic(
            directory,
            "Excel workbook generation failed; CSV files remain usable: "
            + str(metrics.sanitize_for_output(str(exc))),
        )
        return None
```

Call the wrapper after the New API block and before `write_report_guidance`. Add the workbook to `REPORT_DESCRIPTIONS`. Add an XLSX entry to `OUTPUT_TABLE_SPECS` using grain `summary/PT1M`, main fields `overview,minute comparison,Azure usage,status`, and purpose `Customer-readable usage reconciliation workbook`.

Update `format_output_table` so non-CSV entries use `-` for row count rather than calling `_csv_data_row_count`.

- [ ] **Step 4: Make the manifest include the workbook generated in the same run**

Because the workbook is created before `write_report_guidance`, its existing recursive file scan must include it. Assert the manifest contains `foundry_usage_reconciliation.xlsx` and that no duplicate manifest entry is created.

- [ ] **Step 5: Rewrite the output section of README for v2**

Place the workbook first in the output table and document its five sheets, source CSVs, PT1M meaning, New API-not-configured behavior, Excel row-limit fallback, and the boundary that it is not the Azure invoice or a 70% discount calculation. Add `excel_report.py` to the project-structure block and retain the Diagnostic Settings roadmap.

- [ ] **Step 6: Run integration and complete tests, then commit**

Run:

```powershell
python -m pytest tests/test_foundry_usage.py -q
python -m pytest tests -q
```

Expected: both commands exit zero.

```powershell
git add foundry_usage.py tests/test_foundry_usage.py README.md
git commit -m "feat: integrate Excel report into foundry usage"
```

---

### Task 4: Generate a synthetic workbook and perform spreadsheet QA

**Files:**
- Create temporarily outside Git: `outputs/v2-workbook-qa/report-synthetic/*`
- Create final QA workbook: `outputs/v2-workbook-qa/foundry_usage_reconciliation.xlsx`

**Interfaces:**
- Consumes: synthetic CSV/JSON inputs containing no customer identifiers.
- Produces: a workbook used for formula, value, visual, and privacy verification.

- [ ] **Step 1: Generate a representative synthetic report**

Use a short Python command or test fixture to create at least two UTC minutes, two metric families, one 429 row, one 5xx row, matched and unmatched New API rows, and cache-read/write values. Call `write_usage_reconciliation_workbook` and copy only the final workbook to `outputs/v2-workbook-qa/foundry_usage_reconciliation.xlsx`.

- [ ] **Step 2: Inspect workbook structure and formulas with artifact-tool**

Import the generated workbook with `SpreadsheetFile.importXlsx`, inspect `核对总览!A1:D35` including values/formulas, and run a regex formula-error scan for `#REF!|#DIV/0!|#VALUE!|#NAME\?|#N/A`. Expected: required formulas are present and the error scan returns no matches.

- [ ] **Step 3: Render every sheet and perform a visual pass**

Render all five sheets at a legible scale. Confirm dark-blue/white headers, readable Chinese labels, visible KPI/boundary panels, usable filters/frozen headers, warnings on comparison/error rows, no clipped key headers, and no blank default sheet. Repair only concrete defects, rerun tests, regenerate the workbook, and rerender affected sheets.

- [ ] **Step 4: Verify representative totals and privacy**

Compare workbook formulas and source CSV totals for requests, input/output/total tokens, and 429/5xx values. Scan repository tracked files, the v2 ZIP staging tree, and the QA workbook extracted strings for credentials, UUID-shaped subscription IDs, source workbook values, prompts, responses, usernames, IP addresses, and New API request IDs.

- [ ] **Step 5: Commit any QA-driven corrections**

Run the full suite first. If a correction was needed, commit only the relevant source and test files:

```powershell
python -m pytest tests -q
git add excel_report.py tests/test_excel_report.py
git commit -m "fix: polish reconciliation workbook output"
```

---

### Task 5: Build and publish GitHub v2.0.0

**Files:**
- Create: `outputs/foundry-usage-v2.0.0.zip`
- Create: `outputs/foundry-usage-v2.0.0.zip.sha256`
- Modify: Git tag/release metadata only after verification.

**Interfaces:**
- Consumes: clean tracked source at the v2 release commit.
- Produces: pushed `main`, annotated tag `v2.0.0`, and GitHub Release `v2.0.0` with ZIP and SHA-256 assets.

- [ ] **Step 1: Build the release ZIP deterministically**

Archive the customer package under top-level folder `foundry-usage/`. Include source, launchers, config example, requirements, README, tests, and accepted design/plan docs. Exclude `.git`, `.venv*`, `__pycache__`, `.pytest_cache`, generated reports, QA images, and customer/sample data. Preserve executable mode `0755` for `foundry-usage` and `run-audit.sh`.

- [ ] **Step 2: Add archive-content and mode verification**

Update the package ZIP test to recognize the v2 archive filename when present. Verify every archived byte matches the source tree, excluded paths are absent, executable modes are correct, `excel_report.py` exists, and `requirements.txt` contains openpyxl.

- [ ] **Step 3: Run fresh release verification**

Run:

```powershell
python -m pytest tests -q
python -m compileall -q azure_foundry_metrics_audit.py foundry_usage.py excel_report.py
git diff --check
git status --short
```

Expected: zero test failures, compile exit zero, no whitespace errors, and only intentional release artifacts outside the tracked tree.

- [ ] **Step 4: Commit release-test metadata if changed**

```powershell
git add tests/test_metrics_audit.py
git commit -m "test: validate v2 release archive"
```

Skip this commit only when the archive test already covers the new filename without a code change.

- [ ] **Step 5: Push the verified release commit and create v2.0.0**

Confirm `gh auth status`, push `main`, create annotated tag `v2.0.0`, and push the tag. Create a non-draft GitHub Release with concise Chinese notes covering automatic Excel output, five sheets, cross-platform behavior, New API comparison, usage-versus-billing boundary, and Diagnostic Settings roadmap. Upload both release assets.

- [ ] **Step 6: Verify the remote release**

Run:

```powershell
gh release view v2.0.0 --json url,tagName,isDraft,isPrerelease,assets
git status -sb
git rev-parse HEAD
git rev-parse v2.0.0^{}
```

Expected: the release is public, not draft/prerelease, both assets are listed, `main` matches `origin/main`, and the tag resolves to the verified release commit.

