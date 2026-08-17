import csv
import json
import sys
from pathlib import Path

from openpyxl import load_workbook


PACKAGE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_DIR))

import excel_report


COMPARISON_FIELDS = [
    "bucket_start_utc",
    "match_status",
    "match_basis",
    "azure_family",
    "azure_deployment",
    "azure_model_name",
    "new_api_model_name",
    "azure_requests",
    "new_api_requests",
    "new_api_errors",
    "request_difference_new_minus_azure",
    "azure_input_tokens",
    "new_api_input_tokens",
    "input_token_difference_new_minus_azure",
    "azure_output_tokens",
    "new_api_output_tokens",
    "output_token_difference_new_minus_azure",
    "azure_total_tokens",
    "new_api_total_tokens",
    "total_token_difference_new_minus_azure",
    "azure_cache_read_input_tokens",
    "new_api_cache_read_input_tokens",
    "cache_read_token_difference_new_minus_azure",
    "azure_cached_tokens",
    "new_api_cache_write_input_tokens",
    "cache_write_token_difference_new_minus_azure",
    "azure_cache_write_5m_input_tokens",
    "new_api_cache_write_5m_input_tokens",
    "cache_write_5m_token_difference_new_minus_azure",
    "azure_cache_write_1h_input_tokens",
    "new_api_cache_write_1h_input_tokens",
    "cache_write_1h_token_difference_new_minus_azure",
    "new_api_quota",
]


def write_csv(path: Path, headers: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def build_report(tmp_path: Path, *, include_new_api: bool = True) -> Path:
    report_dir = tmp_path / "report-synthetic"
    report_dir.mkdir()
    usage_headers = [
        "minute_utc",
        "family",
        "deployment",
        "model",
        "version",
        "region",
        "rpm",
        "successful_requests",
        "request_429",
        "request_4xx",
        "request_5xx",
        "unclassified_requests",
        "input_tpm",
        "output_tpm",
        "total_tpm",
        "active_tpm",
        "cache_read_input_tpm",
        "cache_write_input_tpm",
        "cache_write_5m_input_tpm",
        "cache_write_1h_input_tpm",
        "audio_input_tpm",
        "audio_output_tpm",
        "source_metrics",
    ]
    write_csv(
        report_dir / "usage_by_minute.csv",
        usage_headers,
        [
            {
                "minute_utc": "2026-08-17T03:00:00Z",
                "family": "azure_openai",
                "deployment": "demo-deployment",
                "model": "gpt-demo",
                "version": "2026-01-01",
                "region": "eastus2",
                "rpm": 10,
                "successful_requests": 8,
                "request_429": 1,
                "request_4xx": 0,
                "request_5xx": 1,
                "unclassified_requests": 0,
                "input_tpm": 1000,
                "output_tpm": 400,
                "total_tpm": 1400,
                "active_tpm": 1100,
                "cache_read_input_tpm": 100,
                "cache_write_input_tpm": 20,
                "cache_write_5m_input_tpm": 10,
                "cache_write_1h_input_tpm": 5,
                "audio_input_tpm": 0,
                "audio_output_tpm": 0,
                "source_metrics": "AzureOpenAIRequests,ProcessedPromptTokens",
            },
            {
                "minute_utc": "2026-08-17T03:01:00Z",
                "family": "models",
                "deployment": "models-deployment",
                "model": "model-demo",
                "version": "1",
                "region": "eastus2",
                "rpm": 2,
                "successful_requests": 2,
                "request_429": 0,
                "request_4xx": 0,
                "request_5xx": 0,
                "unclassified_requests": 0,
                "input_tpm": 200,
                "output_tpm": 50,
                "total_tpm": 250,
                "active_tpm": 0,
                "cache_read_input_tpm": 0,
                "cache_write_input_tpm": 0,
                "cache_write_5m_input_tpm": 0,
                "cache_write_1h_input_tpm": 0,
                "audio_input_tpm": 0,
                "audio_output_tpm": 0,
                "source_metrics": "ModelRequests,InputTokens",
            },
        ],
    )

    request_headers = [
        "metric_name",
        "metric_display_name",
        "category",
        "family",
        "group",
        "unit",
        "time_utc",
        "total",
        "average",
        "minimum",
        "maximum",
        "count",
        "ModelDeploymentName",
        "ModelName",
        "StatusCode",
        "OperationName",
        "ClientIP",
        "subscription_id",
        "request_id",
    ]
    write_csv(
        report_dir / "requests_by_status.csv",
        request_headers,
        [
            {
                "metric_name": "AzureOpenAIRequests",
                "metric_display_name": "Azure OpenAI Requests",
                "category": "Usage",
                "family": "azure_openai",
                "group": "requests",
                "unit": "Count",
                "time_utc": "2026-08-17T03:00:00Z",
                "total": 1,
                "average": "",
                "minimum": "",
                "maximum": "",
                "count": "",
                "ModelDeploymentName": "demo-deployment",
                "ModelName": "gpt-demo",
                "StatusCode": "429",
                "OperationName": "ChatCompletions_Create",
                "ClientIP": "203.0.113.10",
                "subscription_id": "synthetic-sensitive-subscription",
                "request_id": "synthetic-sensitive-request",
            }
        ],
    )

    if include_new_api:
        comparison_rows = [dict.fromkeys(COMPARISON_FIELDS, "") for _ in range(2)]
        comparison_rows[0].update(
            {
                "bucket_start_utc": "2026-08-17T03:00:00Z",
                "match_status": "matched",
                "match_basis": "deployment",
                "azure_family": "azure_openai",
                "azure_deployment": "demo-deployment",
                "azure_model_name": "gpt-demo",
                "new_api_model_name": "demo-deployment",
                "azure_requests": 10,
                "new_api_requests": 11,
                "new_api_errors": 1,
                "request_difference_new_minus_azure": 1,
                "azure_input_tokens": 1000,
                "new_api_input_tokens": 1050,
                "input_token_difference_new_minus_azure": 50,
                "azure_output_tokens": 400,
                "new_api_output_tokens": 410,
                "output_token_difference_new_minus_azure": 10,
                "azure_total_tokens": 1400,
                "new_api_total_tokens": 1460,
                "total_token_difference_new_minus_azure": 60,
                "azure_cache_read_input_tokens": 100,
                "new_api_cache_read_input_tokens": 100,
                "cache_read_token_difference_new_minus_azure": 0,
                "azure_cached_tokens": 20,
                "new_api_cache_write_input_tokens": 20,
                "cache_write_token_difference_new_minus_azure": 0,
                "azure_cache_write_5m_input_tokens": 10,
                "new_api_cache_write_5m_input_tokens": 10,
                "cache_write_5m_token_difference_new_minus_azure": 0,
                "azure_cache_write_1h_input_tokens": 5,
                "new_api_cache_write_1h_input_tokens": 5,
                "cache_write_1h_token_difference_new_minus_azure": 0,
                "new_api_quota": 250,
            }
        )
        comparison_rows[1].update(
            {
                "bucket_start_utc": "2026-08-17T03:01:00Z",
                "match_status": "new_api_unmatched",
                "new_api_model_name": "unmatched-demo",
                "new_api_requests": 2,
                "new_api_input_tokens": 200,
                "new_api_output_tokens": 50,
                "new_api_total_tokens": 250,
            }
        )
        write_csv(
            report_dir / "new_api_azure_comparison.csv",
            COMPARISON_FIELDS,
            comparison_rows,
        )

    (report_dir / "run_info.json").write_text(
        json.dumps(
            {
                "account_name": "demo-foundry-account",
                "start_time_utc": "2026-08-17T03:00:00Z",
                "end_time_utc": "2026-08-17T04:00:00Z",
                "resource_id": "/subscriptions/synthetic-sensitive-subscription/resourceGroups/demo/providers/Microsoft.CognitiveServices/accounts/demo",
            }
        ),
        encoding="utf-8",
    )
    return report_dir


def workbook_text(workbook) -> str:
    return "\n".join(
        str(cell.value)
        for worksheet in workbook.worksheets
        for row in worksheet.iter_rows()
        for cell in row
        if cell.value is not None
    )


def test_writes_five_sheet_formula_driven_workbook(tmp_path):
    report_dir = build_report(tmp_path)

    path = excel_report.write_usage_reconciliation_workbook(
        report_dir, new_api_status="success"
    )
    workbook = load_workbook(path, data_only=False)

    assert workbook.sheetnames == [
        "核对总览",
        "分钟对账",
        "Azure分钟用量",
        "请求状态",
        "字段说明",
    ]
    assert workbook["核对总览"]["A1"].value == "Foundry 用量核对总览"
    assert workbook["核对总览"]["B8"].value == (
        '=SUMIF(\'Azure分钟用量\'!B:B,"azure_openai",\'Azure分钟用量\'!G:G)'
    )
    assert workbook["核对总览"]["D15"].value == "Models 指标（独立口径）"
    assert workbook["核对总览"]["E17"].value == (
        '=SUMIF(\'Azure分钟用量\'!B:B,"models",\'Azure分钟用量\'!G:G)'
    )
    assert workbook["核对总览"]["F17"].value == (
        '=SUMIF(\'分钟对账\'!D:D,"models",\'分钟对账\'!I:I)'
    )
    assert workbook["核对总览"]["G17"].value == "=F17-E17"
    assert workbook["分钟对账"].freeze_panes == "A4"
    assert workbook["Azure分钟用量"].freeze_panes == "A4"
    assert workbook["请求状态"].freeze_panes == "A4"
    assert workbook["Azure分钟用量"].auto_filter.ref is not None
    assert workbook["请求状态"]["G4"].value == "2026-08-17T03:00:00Z"
    assert workbook.calculation.fullCalcOnLoad is True
    assert len(workbook["分钟对账"].conditional_formatting) > 0
    warning_cell = workbook["Azure分钟用量"]["I4"]
    assert warning_cell.fill.fill_type == "solid"
    assert warning_cell.font.color.rgb.endswith("C00000")


def test_missing_new_api_creates_explanatory_sheet(tmp_path):
    report_dir = build_report(tmp_path, include_new_api=False)

    path = excel_report.write_usage_reconciliation_workbook(
        report_dir, new_api_status="not_configured"
    )
    workbook = load_workbook(path, data_only=False)

    assert workbook["分钟对账"]["A4"].value == "New API 未配置"
    assert "Azure" in workbook["分钟对账"]["A5"].value


def test_row_limit_warns_and_keeps_source_csv_untouched(tmp_path):
    report_dir = build_report(tmp_path)
    original = (report_dir / "usage_by_minute.csv").read_bytes()

    path = excel_report.write_usage_reconciliation_workbook(
        report_dir, new_api_status="success", max_data_rows=1
    )
    workbook = load_workbook(path, data_only=False)

    assert "完整 CSV" in workbook["Azure分钟用量"]["A2"].value
    assert workbook["Azure分钟用量"].max_row == 4
    assert (report_dir / "usage_by_minute.csv").read_bytes() == original


def test_workbook_excludes_sensitive_source_fields(tmp_path):
    report_dir = build_report(tmp_path)

    path = excel_report.write_usage_reconciliation_workbook(
        report_dir, new_api_status="success"
    )
    combined_text = workbook_text(load_workbook(path, data_only=False))

    assert "subscription" not in combined_text.lower()
    assert "request_id" not in combined_text.lower()
    assert "203.0.113.10" not in combined_text
    assert "synthetic-sensitive" not in combined_text
