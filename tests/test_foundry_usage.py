import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest


PACKAGE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_DIR))

import foundry_usage as app


def completed(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


def test_make_audit_config_uses_requested_lookback():
    now = datetime(2026, 8, 17, 4, 0, tzinfo=timezone.utc)
    config = app.make_audit_config(
        "/subscriptions/sub/resourceGroups/rg/providers/"
        "Microsoft.CognitiveServices/accounts/foundry",
        720,
        now=now,
    )

    assert config.start_time_utc == "2026-07-18T04:00:00Z"
    assert config.end_time_utc == "2026-08-17T04:00:00Z"
    assert config.auth_mode == "azure-cli"


def test_resolve_time_window_defaults_to_720_hours():
    now = datetime(2026, 8, 17, 4, 0, tzinfo=timezone.utc)

    start, end = app.resolve_time_window(None, None, None, now=now)

    assert start == datetime(2026, 7, 18, 4, 0, tzinfo=timezone.utc)
    assert end == now


def test_resolve_time_window_accepts_exact_utc_range():
    start, end = app.resolve_time_window(
        None,
        "2026-08-01T00:00:00Z",
        "2026-08-08T00:00:00Z",
    )

    assert start == datetime(2026, 8, 1, tzinfo=timezone.utc)
    assert end == datetime(2026, 8, 8, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("time_hours", "start", "end", "message"),
    [
        (24, "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z", "cannot be combined"),
        (None, "2026-08-01T00:00:00Z", None, "must be provided together"),
        (None, None, "2026-08-02T00:00:00Z", "must be provided together"),
        (None, "2026-08-01 00:00:00", "2026-08-02T00:00:00Z", "YYYY-MM-DD"),
        (None, "2026-08-03T00:00:00Z", "2026-08-02T00:00:00Z", "earlier"),
    ],
)
def test_resolve_time_window_rejects_invalid_modes(time_hours, start, end, message):
    with pytest.raises(app.AppError, match=message):
        app.resolve_time_window(time_hours, start, end)


def test_parser_defaults_to_month_and_exposes_fixed_utc_flags():
    parser = app.build_parser()

    defaults = parser.parse_args([])
    fixed = parser.parse_args(
        ["--start", "2026-08-01T00:00:00Z", "--end", "2026-08-02T00:00:00Z"]
    )

    assert defaults.time is None
    assert fixed.start == "2026-08-01T00:00:00Z"
    assert fixed.end == "2026-08-02T00:00:00Z"


@pytest.mark.parametrize("value", [0, -1, "many", 24.5])
def test_validate_time_hours_rejects_invalid_values(value):
    with pytest.raises(app.AppError, match="positive whole number"):
        app.validate_time_hours(value)


def test_ensure_azure_login_reuses_cached_identity():
    calls = []

    def runner(args, **kwargs):
        calls.append(args)
        return completed(args)

    login_performed = app.ensure_azure_login(runner)

    assert login_performed is False
    assert calls == [["az", "account", "show", "--output", "none"]]


def test_ensure_azure_login_uses_device_code_when_cache_missing():
    calls = []

    def runner(args, **kwargs):
        calls.append((args, kwargs))
        if args[:3] == ["az", "account", "show"]:
            return completed(args, returncode=1)
        return completed(args)

    login_performed = app.ensure_azure_login(runner)

    assert login_performed is True
    assert calls[-1][0] == ["az", "login", "--use-device-code", "--output", "none"]
    assert calls[-1][1].get("capture_output") is not True


def test_parse_subscriptions_and_select_by_number_without_printing_full_id():
    subscriptions = app.parse_subscriptions(
        [
            {"id": "00000000-0000-0000-0000-000000000001", "name": "Dev", "isDefault": False},
            {"id": "00000000-0000-0000-0000-000000000002", "name": "Prod", "isDefault": True},
        ]
    )
    output = []

    selected = app.select_numbered(
        subscriptions,
        title="Select subscription",
        input_fn=lambda _: "1",
        print_fn=output.append,
    )

    assert selected.name == "Prod"
    assert selected.subscription_id.endswith("0002")
    assert any("Prod" in line and "0002" in line for line in output)
    assert not any("00000000-0000-0000-0000-000000000002" in line for line in output)


def test_parse_accounts_keeps_only_cognitive_service_accounts():
    accounts = app.parse_accounts(
        [
            {
                "id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/aoai",
                "name": "aoai",
                "resourceGroup": "rg",
                "kind": "OpenAI",
                "location": "eastus",
            },
            {"id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/skip"},
        ]
    )

    assert [account.name for account in accounts] == ["aoai"]


def test_bootstrap_prompts_before_azure_cli_install():
    script = (PACKAGE_DIR / "foundry-usage").read_text(encoding="utf-8")

    assert "InstallAzureCLIDeb" in script
    assert "[y/N]" in script
    assert "/etc/os-release" in script
    assert "az login" not in script


def test_windows_cmd_bootstrap_checks_dependencies_and_runs_same_app():
    script = (PACKAGE_DIR / "foundry-usage.cmd").read_text(encoding="utf-8")

    assert "where az" in script
    assert "[y/N]" in script
    assert "winget install --exact --id Microsoft.AzureCLI" in script
    assert ".venv-windows" in script
    assert "foundry_usage.py" in script
    assert "sys.version_info < (3, 10)" in script
    assert "sys.version_info ^< (3, 10)" not in script
    assert "import azure.identity" in script
    assert "Installing required Python packages" in script
    assert "AZURE_CLIENT_SECRET=" not in script


def test_validate_new_api_url_requires_https_except_localhost():
    assert app.validate_new_api_url("https://newapi.example.com/") == "https://newapi.example.com"
    assert app.validate_new_api_url("http://localhost:3000") == "http://localhost:3000"
    with pytest.raises(app.AppError, match="HTTPS"):
        app.validate_new_api_url("http://newapi.example.com")


def test_fetch_new_api_logs_paginates_consumption_and_error_logs():
    calls = []

    def transport(url, headers, params):
        calls.append((url, headers, dict(params)))
        log_type = int(params["type"])
        page = int(params["p"])
        items = []
        if log_type == 2 and page == 1:
            items = [{"id": 1, "type": 2}, {"id": 2, "type": 2}]
        elif log_type == 2 and page == 2:
            items = [{"id": 3, "type": 2}]
        elif log_type == 5 and page == 1:
            items = [{"id": 4, "type": 5}]
        total = 3 if log_type == 2 else (1 if log_type == 5 else 0)
        return {"success": True, "data": {"items": items, "total": total}}

    logs = app.fetch_new_api_logs(
        "https://newapi.example.com",
        "secret-value",
        100,
        200,
        transport=transport,
        page_size=2,
    )

    assert [item["id"] for item in logs] == [1, 2, 3, 4]
    assert [call[2]["type"] for call in calls] == ["2", "2", "4", "5"]
    assert all(call[1]["Authorization"] == "Bearer secret-value" for call in calls)
    assert all(call[2]["start_timestamp"] == "100" for call in calls)


def test_fetch_new_api_logs_hides_rejected_response_message():
    def transport(url, headers, params):
        return {"success": False, "message": "private-user sk-secret 203.0.113.1"}

    with pytest.raises(app.AppError) as error:
        app.fetch_new_api_logs(
            "https://newapi.example.com", "secret-value", 100, 200, transport=transport
        )

    assert "private-user" not in str(error.value)
    assert "sk-secret" not in str(error.value)
    assert "203.0.113.1" not in str(error.value)


def test_fetch_new_api_logs_turns_invalid_total_into_app_error():
    def transport(url, headers, params):
        return {"success": True, "data": {"items": [{"type": 2}], "total": "invalid"}}

    with pytest.raises(app.AppError, match="invalid total"):
        app.fetch_new_api_logs(
            "https://newapi.example.com", "secret-value", 100, 200, transport=transport
        )


def test_normalize_new_api_log_extracts_comparison_fields_without_pii():
    row = app.normalize_new_api_log(
        {
            "id": 9,
            "user_id": 1,
            "username": "private-user",
            "ip": "203.0.113.1",
            "created_at": 1786939200,
            "type": 2,
            "content": "",
            "model_name": "gpt-test",
            "prompt_tokens": 100,
            "completion_tokens": 25,
            "quota": 88,
            "use_time": 3,
            "is_stream": True,
            "channel": 7,
            "channel_name": "Azure",
            "group": "default",
            "request_id": "request-1",
            "upstream_request_id": "upstream-1",
            "other": json.dumps(
                {
                    "cache_tokens": 60,
                    "cache_creation_tokens": 20,
                    "cache_creation_tokens_5m": 12,
                    "cache_creation_tokens_1h": 8,
                    "model_ratio": 1.5,
                    "group_ratio": 0.7,
                    "completion_ratio": 2,
                    "cache_ratio": 0.1,
                    "frt": 350,
                    "request_path": "/v1/responses",
                    "billing_source": "wallet",
                    "admin_info": {"use_channel": ["7"]},
                }
            ),
        }
    )

    assert row["created_at_utc"] == "2026-08-17T04:00:00Z"
    assert row["bucket_start_utc"] == "2026-08-17T04:00:00Z"
    assert row["input_tokens"] == 100
    assert row["output_tokens"] == 25
    assert row["total_tokens"] == 125
    assert row["cache_read_input_tokens"] == 60
    assert row["cache_write_5m_input_tokens"] == 12
    assert row["cache_write_1h_input_tokens"] == 8
    assert row["first_response_time_ms"] == 350
    assert "username" not in row
    assert "ip" not in row
    assert "user_id" not in row
    assert "admin_info" not in json.dumps(row)


def test_normalize_new_api_log_buckets_usage_by_minute():
    created_at = int(
        datetime(2026, 8, 17, 4, 23, 45, tzinfo=timezone.utc).timestamp()
    )

    row = app.normalize_new_api_log(
        {"created_at": created_at, "type": 2, "model_name": "gpt-test"}
    )

    assert row["created_at_utc"] == "2026-08-17T04:23:45Z"
    assert row["bucket_start_utc"] == "2026-08-17T04:23:00Z"


def test_normalize_new_api_error_extracts_status_code_without_error_content():
    row = app.normalize_new_api_log(
        {
            "created_at": 1786939200,
            "type": 5,
            "content": "status_code=429, The usage limit has been reached",
            "model_name": "gpt-test",
            "request_id": "request-error-1",
        }
    )

    assert row["log_type"] == "error"
    assert row["log_type_code"] == 5
    assert row["http_status_code"] == 429
    assert "content" not in row
    assert "usage limit" not in json.dumps(row).lower()


def test_normalize_new_api_type_4_status_code_supports_legacy_error_logs():
    row = app.normalize_new_api_log(
        {
            "created_at": 1786939200,
            "type": 4,
            "content": "status_code=500, upstream failed",
        }
    )

    assert row["log_type"] == "error"
    assert row["log_type_code"] == 4
    assert row["http_status_code"] == 500


def test_new_api_system_log_is_retained_but_not_counted_as_request():
    system_row = app.normalize_new_api_log(
        {"created_at": 1786939200, "type": 4, "content": "maintenance completed"}
    )

    assert system_row["log_type"] == "system"
    assert app.build_new_api_azure_comparison([system_row], []) == []


def test_build_comparison_keeps_azure_metric_families_separate():
    new_rows = [
        {
            "bucket_start_utc": "2026-08-17T04:00:00Z",
            "model_name": "gpt-test",
            "log_type": "consume",
            "request_count": 1,
            "input_tokens": 100,
            "output_tokens": 25,
            "total_tokens": 125,
            "cache_read_input_tokens": 60,
            "cache_write_input_tokens": 20,
            "cache_write_5m_input_tokens": 12,
            "cache_write_1h_input_tokens": 8,
            "quota": 88,
        }
    ]
    azure_rows = [
        {"time_utc": "2026-08-17T04:00:00Z", "family": "azure_openai", "group": "requests", "metric_name": "AzureOpenAIRequests", "ModelDeploymentName": "gpt-test", "total": 1},
        {"time_utc": "2026-08-17T04:00:00Z", "family": "models", "group": "requests", "metric_name": "ModelRequests", "ModelDeploymentName": "gpt-test", "total": 1},
        {"time_utc": "2026-08-17T04:00:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "ProcessedPromptTokens", "ModelDeploymentName": "gpt-test", "total": 100},
        {"time_utc": "2026-08-17T04:00:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "GeneratedTokens", "ModelDeploymentName": "gpt-test", "total": 25},
        {"time_utc": "2026-08-17T04:00:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "CachedTokens", "ModelDeploymentName": "gpt-test", "total": 20},
        {"time_utc": "2026-08-17T04:00:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "InputTokensEphemeral5m", "ModelDeploymentName": "gpt-test", "total": 12},
        {"time_utc": "2026-08-17T04:00:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "InputTokensEphemeral1h", "ModelDeploymentName": "gpt-test", "total": 8},
    ]

    comparison = app.build_new_api_azure_comparison(new_rows, azure_rows)

    assert len(comparison) == 2
    assert {row["azure_family"] for row in comparison} == {"azure_openai", "models"}
    assert all(row["new_api_requests"] == 1 for row in comparison)
    assert all(row["match_status"] == "matched" for row in comparison)
    azure_openai = next(row for row in comparison if row["azure_family"] == "azure_openai")
    assert azure_openai["input_token_difference_new_minus_azure"] == 0
    assert azure_openai["cache_write_token_difference_new_minus_azure"] == 0
    assert azure_openai["cache_write_5m_token_difference_new_minus_azure"] == 0
    assert azure_openai["cache_write_1h_token_difference_new_minus_azure"] == 0


def test_build_comparison_preserves_unmatched_new_api_model():
    rows = app.build_new_api_azure_comparison(
        [
            {
                "bucket_start_utc": "2026-08-17T04:00:00Z",
                "model_name": "mapped-name",
                "log_type": "error",
                "request_count": 1,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "cache_read_input_tokens": 0,
                "quota": 0,
            }
        ],
        [],
    )

    assert rows[0]["match_status"] == "new_api_unmatched"
    assert rows[0]["new_api_errors"] == 1


def test_comparison_falls_back_from_deployment_to_azure_model_name():
    comparison = app.build_new_api_azure_comparison(
        [
            {
                "bucket_start_utc": "2026-08-17T04:00:00Z",
                "model_name": "gpt-model",
                "log_type": "consume",
                "request_count": 1,
                "input_tokens": 10,
                "output_tokens": 2,
                "total_tokens": 12,
                "cache_read_input_tokens": 0,
                "quota": 1,
            }
        ],
        [
            {
                "time_utc": "2026-08-17T04:00:00Z",
                "family": "models",
                "group": "requests",
                "metric_name": "ModelRequests",
                "ModelDeploymentName": "different-deployment",
                "ModelName": "gpt-model",
                "total": 1,
            }
        ],
    )

    assert comparison[0]["match_status"] == "matched"
    assert comparison[0]["match_basis"] == "model"


def test_comparison_does_not_duplicate_ambiguous_model_fallback():
    new_rows = [
        {
            "bucket_start_utc": "2026-08-17T04:00:00Z",
            "model_name": "gpt-model",
            "log_type": "consume",
            "request_count": 10,
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
        }
    ]
    azure_rows = [
        {
            "time_utc": "2026-08-17T04:00:00Z",
            "family": "azure_openai",
            "group": "requests",
            "metric_name": "AzureOpenAIRequests",
            "ModelDeploymentName": deployment,
            "ModelName": "gpt-model",
            "total": 5,
        }
        for deployment in ("deployment-a", "deployment-b")
    ]

    comparison = app.build_new_api_azure_comparison(new_rows, azure_rows)

    azure_rows_out = [row for row in comparison if row["azure_family"] == "azure_openai"]
    assert len(azure_rows_out) == 2
    assert all(row["match_status"] == "ambiguous_model_match" for row in azure_rows_out)
    assert all(row["new_api_requests"] is None for row in azure_rows_out)
    assert sum(row.get("new_api_requests") or 0 for row in comparison) == 10


def test_write_new_api_outputs_and_report_guidance(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "summary.csv").write_text("family,request_total\n", encoding="utf-8")
    normalized = [
        {
            "created_at_utc": "2026-08-17T04:00:00Z",
            "bucket_start_utc": "2026-08-17T04:00:00Z",
            "log_type": "consume",
            "request_count": 1,
            "model_name": "gpt-test",
            "input_tokens": 10,
            "output_tokens": 2,
            "total_tokens": 12,
            "cache_read_input_tokens": 5,
            "quota": 7,
        }
    ]
    comparison = app.build_new_api_azure_comparison(normalized, [])

    app.write_new_api_outputs(report_dir, normalized, comparison)
    app.write_report_guidance(
        report_dir,
        start_time_utc="2026-08-16T04:00:00Z",
        end_time_utc="2026-08-17T04:00:00Z",
        azure_datapoints=3,
        new_api_status="success",
        new_api_records=1,
    )

    assert (report_dir / "new_api_logs.csv").is_file()
    assert (report_dir / "new_api_azure_comparison.csv").is_file()
    assert (report_dir / "new_api_field_mapping.csv").is_file()
    readme = (report_dir / "REPORT_README.txt").read_text(encoding="utf-8")
    assert "summary.csv" in readme
    assert "new_api_azure_comparison.csv" in readme
    manifest = json.loads((report_dir / "report_manifest.json").read_text(encoding="utf-8"))
    assert manifest["new_api_status"] == "success"
    assert manifest["new_api_records"] == 1
    assert manifest["usage_interval"] == "PT1M"
    assert manifest["auxiliary_interval"] == "PT1H"
    assert any(item["path"] == "new_api_logs.csv" for item in manifest["files"])
    combined = "\n".join(path.read_text(encoding="utf-8-sig") for path in report_dir.glob("*.csv"))
    assert "private-user" not in combined
    assert "203.0.113.1" not in combined


def test_format_output_table_lists_grain_rows_fields_and_purpose(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "usage_by_minute.csv").write_text(
        "minute_utc,rpm,input_tpm,output_tpm\n"
        "2026-08-17T04:23:00Z,2,10,4\n",
        encoding="utf-8-sig",
    )
    (report_dir / "summary.csv").write_text(
        "family,request_total\nazure_openai,2\n", encoding="utf-8-sig"
    )
    (report_dir / "foundry_usage_reconciliation.xlsx").write_bytes(b"synthetic")

    lines = app.format_output_table(report_dir)
    output = "\n".join(lines)

    assert "usage_by_minute.csv" in output
    assert "PT1M" in output
    assert "1" in output
    assert "rpm,input_tpm,output_tpm" in output
    assert "TPM/RPM" in output
    assert "foundry_usage_reconciliation.xlsx" in output
    assert "summary/PT1M" in output
    assert app.REPORT_DESCRIPTIONS["foundry_usage_reconciliation.xlsx"]
    assert any(
        item[0] == "foundry_usage_reconciliation.xlsx"
        for item in app.OUTPUT_TABLE_SPECS
    )


def test_generate_excel_report_appends_diagnostic_on_failure(tmp_path, monkeypatch):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "diagnostics.txt").write_text("- existing\n", encoding="utf-8")

    def fail_writer(*args, **kwargs):
        raise OSError("synthetic failure")

    monkeypatch.setattr(
        app.excel_report, "write_usage_reconciliation_workbook", fail_writer
    )

    result = app.generate_excel_report(report_dir, new_api_status="not_configured")

    assert result is None
    diagnostics = (report_dir / "diagnostics.txt").read_text(encoding="utf-8")
    assert "Excel workbook generation failed" in diagnostics
    assert "CSV files remain usable" in diagnostics
    assert "synthetic failure" in diagnostics


def test_workbook_is_included_once_in_report_manifest(tmp_path, monkeypatch):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "diagnostics.txt").write_text("", encoding="utf-8")

    def write_synthetic_workbook(directory, **kwargs):
        path = Path(directory) / "foundry_usage_reconciliation.xlsx"
        path.write_bytes(b"synthetic workbook")
        return path

    monkeypatch.setattr(
        app.excel_report,
        "write_usage_reconciliation_workbook",
        write_synthetic_workbook,
    )

    path = app.generate_excel_report(report_dir, new_api_status="not_configured")
    app.write_report_guidance(
        report_dir,
        start_time_utc="2026-08-16T04:00:00Z",
        end_time_utc="2026-08-17T04:00:00Z",
        azure_datapoints=0,
        new_api_status="not_configured",
        new_api_records=0,
    )

    assert path == report_dir / "foundry_usage_reconciliation.xlsx"
    manifest = json.loads(
        (report_dir / "report_manifest.json").read_text(encoding="utf-8")
    )
    entries = [
        item
        for item in manifest["files"]
        if item["path"] == "foundry_usage_reconciliation.xlsx"
    ]
    assert len(entries) == 1
    assert entries[0]["description"] == app.REPORT_DESCRIPTIONS[path.name]


def test_report_guidance_exists_even_without_new_api(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    app.write_new_api_field_mapping(report_dir)
    app.write_report_guidance(
        report_dir,
        start_time_utc="2026-08-16T04:00:00Z",
        end_time_utc="2026-08-17T04:00:00Z",
        azure_datapoints=0,
        new_api_status="not_configured",
        new_api_records=0,
    )

    assert (report_dir / "new_api_field_mapping.csv").is_file()
    assert "not configured" in (report_dir / "REPORT_README.txt").read_text(encoding="utf-8").lower()


def test_readme_documents_current_cross_platform_app_and_outputs():
    readme = (PACKAGE_DIR / "README.md").read_text(encoding="utf-8")

    assert "./foundry-usage" in readme
    assert "foundry-usage.cmd" in readme
    assert "默认查询最近 720 小时" in readme
    assert "--time 24" in readme
    assert "--time 168" in readme
    assert "--start 2026-08-01T00:00:00Z --end 2026-08-08T00:00:00Z" in readme
    assert "usage_by_minute.csv" in readme
    assert "PT1M" in readme
    assert "PT1H" in readme
    assert "NEW_API_ACCESS_TOKEN" in readme
    assert "--new-api-url" in readme
    assert "foundry_usage_reconciliation.xlsx" in readme
    assert "核对总览" in readme
    assert "分钟对账" in readme
    assert "不是 Azure 最终账单" in readme
    assert "## 项目结构" in readme
    assert "## 二次开发" in readme
    assert "## Roadmap" in readme
    assert "Diagnostic Settings" in readme
    assert "## 使用托管身份" not in readme
    assert "## 使用服务主体" not in readme
    assert "## 配置项" not in readme
