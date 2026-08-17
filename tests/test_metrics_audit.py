import json
import os
import sys
from pathlib import Path, PurePosixPath

import pytest


PACKAGE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_DIR))

import azure_foundry_metrics_audit as audit


def make_definition(
    name,
    category,
    *,
    unit="Count",
    primary="Total",
    aggregations=None,
    dimensions=None,
    time_grains=None,
):
    return {
        "name": {"value": name, "localizedValue": name},
        "category": category,
        "unit": unit,
        "primaryAggregationType": primary,
        "supportedAggregationTypes": aggregations or [primary],
        "dimensions": [
            {"value": value, "localizedValue": value}
            for value in (dimensions or [])
        ],
        "metricAvailabilities": [
            {"timeGrain": grain, "retention": "P93D"}
            for grain in (time_grains or ["PT1M"])
        ],
    }


def write_config(tmp_path, **overrides):
    payload = {
        "resource_id": (
            "/subscriptions/test-subscription/resourceGroups/test-rg/"
            "providers/Microsoft.CognitiveServices/accounts/test-foundry"
        ),
        "start_time_utc": "2026-08-16T00:00:00Z",
        "end_time_utc": "2026-08-16T01:00:00Z",
        "interval": "PT1M",
        "deployment_filter": "gpt-test",
        "authentication": {"mode": "device-code"},
    }
    payload.update(overrides)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_sanitize_for_output_redacts_subscription_and_credentials():
    value = {
        "id": "/subscriptions/real-value/resourceGroups/rg/providers/Test/item",
        "access_token": "secret-token",
        "nested": {
            "client_secret": "secret-value",
            "accessToken": "camel-secret",
            "client-secret": "dash-secret",
            "tenantId": "tenant-value",
            "subscription-id": "subscription-value",
        },
    }

    sanitized = audit.sanitize_for_output(value)

    assert sanitized["id"].startswith("/subscriptions/<redacted>/")
    assert sanitized["access_token"] == "<redacted>"
    assert sanitized["nested"]["client_secret"] == "<redacted>"
    assert sanitized["nested"]["accessToken"] == "<redacted>"
    assert sanitized["nested"]["client-secret"] == "<redacted>"
    assert sanitized["nested"]["tenantId"] == "<redacted>"
    assert sanitized["nested"]["subscription-id"] == "<redacted>"
    assert "real-value" not in json.dumps(sanitized)


def test_load_config_normalizes_resource_and_utc_window(tmp_path):
    config = audit.load_config(write_config(tmp_path))

    assert config.account_name == "test-foundry"
    assert config.start_time_utc == "2026-08-16T00:00:00Z"
    assert config.end_time_utc == "2026-08-16T01:00:00Z"
    assert config.deployment_filter == "gpt-test"


def test_load_config_rejects_non_utc_time(tmp_path):
    path = write_config(tmp_path, start_time_utc="2026-08-16T08:00:00+08:00")

    with pytest.raises(audit.ConfigError, match="UTC"):
        audit.load_config(path)


def test_load_config_rejects_singular_subscription_resource_id(tmp_path):
    path = write_config(
        tmp_path,
        resource_id=(
            "/subscription/test-subscription/resourceGroups/test-rg/"
            "providers/Microsoft.CognitiveServices/accounts/test-foundry"
        ),
    )

    with pytest.raises(audit.ConfigError, match="/subscriptions/"):
        audit.load_config(path)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"authentication": None}, "authentication"),
        ({"max_series": "many"}, "max_series"),
        ({"include_metrics": "GeneratedTokens"}, "include_metrics"),
    ],
)
def test_load_config_rejects_malformed_types(tmp_path, override, message):
    with pytest.raises(audit.ConfigError, match=message):
        audit.load_config(write_config(tmp_path, **override))


def test_parse_and_classify_relevant_and_legacy_metrics(tmp_path):
    config = audit.load_config(write_config(tmp_path))
    payload = {
        "value": [
            make_definition(
                "AzureOpenAIRequests",
                "Azure OpenAI - HTTP Requests",
                dimensions=["ModelDeploymentName", "StatusCode"],
            ),
            make_definition(
                "ModelRequests",
                "Models - HTTP Requests",
                dimensions=["ModelDeploymentName", "StatusCode"],
            ),
            make_definition("Latency", "Cognitive Services - HTTP Requests", unit="MilliSeconds", primary="Average"),
            make_definition("RAIRejectedRequests", "ContentSafety - Risks&Safety"),
        ]
    }

    definitions = audit.parse_metric_definitions(payload)
    selections = {item.name: audit.classify_metric(item, config) for item in definitions}

    assert selections["AzureOpenAIRequests"].included is True
    assert selections["AzureOpenAIRequests"].group == "requests"
    assert selections["ModelRequests"].family == "models"
    assert selections["Latency"].included is False
    assert "legacy" in selections["Latency"].reason.lower()
    assert selections["RAIRejectedRequests"].group == "content_safety"


def test_build_metric_query_uses_only_supported_dimensions(tmp_path):
    config = audit.load_config(write_config(tmp_path))
    definition = audit.parse_metric_definitions(
        {
            "value": [
                make_definition(
                    "AzureOpenAIRequests",
                    "Azure OpenAI - HTTP Requests",
                    dimensions=["ModelDeploymentName", "StatusCode", "Region"],
                )
            ]
        }
    )[0]

    query = audit.build_metric_query(definition, config)

    assert query["metricnames"] == "AzureOpenAIRequests"
    assert query["aggregation"] == "Total"
    assert query["AutoAdjustTimegrain"] == "true"
    assert "ModelDeploymentName eq 'gpt-test'" in query["$filter"]
    assert "StatusCode eq '*'" in query["$filter"]
    assert "Region eq '*'" in query["$filter"]
    assert "OperationName" not in query["$filter"]


def test_metric_query_interval_uses_minute_for_usage_and_hour_for_auxiliary(tmp_path):
    config = audit.load_config(write_config(tmp_path, interval="PT1H"))
    definitions = audit.parse_metric_definitions(
        {
            "value": [
                make_definition(
                    "AzureOpenAIRequests",
                    "Azure OpenAI - HTTP Requests",
                    time_grains=["PT1M", "PT1H"],
                ),
                make_definition(
                    "GeneratedTokens",
                    "Azure OpenAI - Usage",
                    time_grains=["PT1M", "PT1H"],
                ),
                make_definition(
                    "AzureOpenAITTLTInMS",
                    "Azure OpenAI - Latency",
                    unit="MilliSeconds",
                    primary="Average",
                    aggregations=["Average"],
                    time_grains=["PT1M", "PT1H"],
                ),
            ]
        }
    )

    intervals = {
        definition.name: audit.metric_query_interval(definition, config)
        for definition in definitions
    }

    assert intervals["AzureOpenAIRequests"] == "PT1M"
    assert intervals["GeneratedTokens"] == "PT1M"
    assert intervals["AzureOpenAITTLTInMS"] == "PT1H"


def test_split_metric_windows_chunks_minute_range_without_gaps():
    windows = audit.split_metric_windows(
        "2026-07-18T00:00:00Z",
        "2026-08-17T00:00:00Z",
        "PT1M",
    )

    assert len(windows) == 5
    assert windows[0] == ("2026-07-18T00:00:00Z", "2026-07-25T00:00:00Z")
    assert windows[-1] == ("2026-08-15T00:00:00Z", "2026-08-17T00:00:00Z")
    assert all(left[1] == right[0] for left, right in zip(windows, windows[1:]))


def test_collect_metrics_merges_minute_chunks(tmp_path):
    config = audit.load_config(
        write_config(
            tmp_path,
            start_time_utc="2026-08-01T00:00:00Z",
            end_time_utc="2026-08-09T00:00:00Z",
            interval="PT1H",
            deployment_filter=None,
        )
    )
    definitions = {
        "value": [
            make_definition(
                "GeneratedTokens",
                "Azure OpenAI - Usage",
                time_grains=["PT1M", "PT1H"],
            )
        ]
    }

    class ChunkClient:
        retry_count = 0

        def __init__(self):
            self.calls = []

        def get_json(self, url, params):
            self.calls.append((url, dict(params)))
            if url.endswith("metricDefinitions"):
                return definitions
            timestamp = params["timespan"].split("/", 1)[0]
            payload = metric_response("GeneratedTokens", 10)
            payload["value"][0]["timeseries"][0]["data"][0]["timeStamp"] = timestamp
            payload["interval"] = params["interval"]
            payload["timespan"] = params["timespan"]
            return payload

    client = ChunkClient()
    result = audit.collect_metrics(config, client)

    assert len(result.rows) == 2
    assert result.inventory[0]["chunk_count"] == 2
    assert result.inventory[0]["requested_interval"] == "PT1M"
    assert len(result.raw_metrics["GeneratedTokens"]["chunks"]) == 2


def test_build_latency_query_requests_average_minimum_and_maximum(tmp_path):
    config = audit.load_config(write_config(tmp_path))
    definition = audit.parse_metric_definitions(
        {
            "value": [
                make_definition(
                    "AzureOpenAITTLTInMS",
                    "Azure OpenAI - Latency",
                    unit="MilliSeconds",
                    primary="Average",
                    aggregations=["Average", "Minimum", "Maximum"],
                    dimensions=["ModelDeploymentName", "ModelName"],
                )
            ]
        }
    )[0]

    query = audit.build_metric_query(definition, config)

    assert query["aggregation"] == "Average,Minimum,Maximum"


def test_token_rate_metric_is_latency_not_token_usage(tmp_path):
    config = audit.load_config(write_config(tmp_path))
    definition = audit.parse_metric_definitions(
        {
            "value": [
                make_definition(
                    "AzureOpenAITokenPerSecond",
                    "Azure OpenAI - Latency",
                    unit="Count",
                    primary="Average",
                    aggregations=["Average", "Minimum", "Maximum"],
                )
            ]
        }
    )[0]

    assert audit.classify_metric(definition, config).group == "latency_capacity"
    assert audit.build_metric_query(definition, config)["aggregation"] == "Average,Minimum,Maximum"


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("AzureOpenAIAvailabilityRate", "Azure OpenAI - HTTP Requests"),
        ("ModelAvailabilityRate", "Models - HTTP Requests"),
    ],
)
def test_availability_metric_is_capacity_not_request_count(tmp_path, name, category):
    config = audit.load_config(write_config(tmp_path))
    definition = audit.parse_metric_definitions(
        {
            "value": [
                make_definition(
                    name,
                    category,
                    unit="Percent",
                    primary="Average",
                    aggregations=["Average", "Minimum", "Maximum"],
                )
            ]
        }
    )[0]

    assert audit.classify_metric(definition, config).group == "latency_capacity"


def test_build_metric_query_omits_top_when_metric_has_no_dimensions(tmp_path):
    config = audit.load_config(write_config(tmp_path))
    definition = audit.parse_metric_definitions(
        {"value": [make_definition("RAISystemEvent", "ContentSafety - Risks&Safety", dimensions=[])]}
    )[0]

    query = audit.build_metric_query(definition, config)

    assert "$filter" not in query
    assert "top" not in query


def test_normalize_metric_response_preserves_dimensions_and_values():
    definition = audit.parse_metric_definitions(
        {
            "value": [
                make_definition(
                    "AzureOpenAIRequests",
                    "Azure OpenAI - HTTP Requests",
                    dimensions=["ModelDeploymentName", "StatusCode"],
                )
            ]
        }
    )[0]
    response = {
        "value": [
            {
                "name": {"value": "AzureOpenAIRequests"},
                "unit": "Count",
                "timeseries": [
                    {
                        "metadatavalues": [
                            {"name": {"value": "ModelDeploymentName"}, "value": "gpt-test"},
                            {"name": {"value": "StatusCode"}, "value": "429"},
                        ],
                        "data": [{"timeStamp": "2026-08-16T00:00:00Z", "total": 3}],
                    }
                ],
            }
        ]
    }

    rows = audit.normalize_metric_response(definition, response)

    assert rows == [
        {
            "metric_name": "AzureOpenAIRequests",
            "metric_display_name": "AzureOpenAIRequests",
            "category": "Azure OpenAI - HTTP Requests",
            "family": "azure_openai",
            "group": "requests",
            "unit": "Count",
            "time_utc": "2026-08-16T00:00:00Z",
            "total": 3,
            "average": None,
            "minimum": None,
            "maximum": None,
            "count": None,
            "ModelDeploymentName": "gpt-test",
            "StatusCode": "429",
        }
    ]


def test_normalize_metric_response_keeps_empty_series_empty():
    definition = audit.parse_metric_definitions(
        {"value": [make_definition("GeneratedTokens", "Azure OpenAI - Usage")]}
    )[0]

    rows = audit.normalize_metric_response(
        definition,
        {"value": [{"name": {"value": "GeneratedTokens"}, "timeseries": []}]},
    )

    assert rows == []


class FakeToken:
    token = "test-token"


class FakeCredential:
    def get_token(self, scope):
        assert scope == audit.RESOURCE_SCOPE
        return FakeToken()


def test_arm_client_retries_throttled_request_once():
    responses = [
        audit.HttpResponse(429, {"error": {"message": "throttled"}}, {"Retry-After": "0"}),
        audit.HttpResponse(200, {"value": [1]}, {}),
    ]
    calls = []
    sleeps = []

    def transport(url, headers, params, timeout):
        calls.append((url, headers, params, timeout))
        return responses.pop(0)

    client = audit.ArmMetricsClient(
        FakeCredential(), transport=transport, sleep=sleeps.append, max_attempts=3
    )

    payload = client.get_json("https://management.azure.com/test", {"a": "b"})

    assert payload == {"value": [1]}
    assert len(calls) == 2
    assert calls[0][1]["Authorization"] == "Bearer test-token"
    assert sleeps == [0.0]
    assert client.retry_count == 1


class FakeMetricsClient:
    def __init__(self, definitions, metric_payloads):
        self.definitions = definitions
        self.metric_payloads = metric_payloads
        self.calls = []

    def get_json(self, url, params):
        self.calls.append((url, params))
        if url.endswith("metricDefinitions"):
            return self.definitions
        metric_name = params["metricnames"]
        response = self.metric_payloads[metric_name]
        if isinstance(response, Exception):
            raise response
        return response


def metric_response(name, value, *, status=None, resource_id="/subscriptions/private-sub/resourceGroups/rg/providers/Test/item"):
    metadata = []
    if status is not None:
        metadata.append({"name": {"value": "StatusCode"}, "value": status})
    return {
        "value": [
            {
                "id": resource_id,
                "name": {"value": name},
                "timeseries": [
                    {
                        "metadatavalues": metadata,
                        "data": [{"timeStamp": "2026-08-16T00:00:00Z", "total": value}],
                    }
                ],
            }
        ]
    }


def test_collect_metrics_continues_after_one_metric_failure(tmp_path):
    config = audit.load_config(write_config(tmp_path, deployment_filter=None))
    definitions = {
        "value": [
            make_definition("AzureOpenAIRequests", "Azure OpenAI - HTTP Requests", dimensions=["StatusCode"]),
            make_definition("GeneratedTokens", "Azure OpenAI - Usage"),
        ]
    }
    client = FakeMetricsClient(
        definitions,
        {
            "AzureOpenAIRequests": metric_response("AzureOpenAIRequests", 10, status="200"),
            "GeneratedTokens": audit.ArmApiError(400, {"error": {"message": "bad metric"}}),
        },
    )

    result = audit.collect_metrics(config, client)

    statuses = {item["metric_name"]: item["query_status"] for item in result.inventory}
    assert statuses["AzureOpenAIRequests"] == "success"
    assert statuses["GeneratedTokens"] == "error"
    assert any("GeneratedTokens" in message for message in result.diagnostics)
    assert len(result.rows) == 1


def test_collect_metrics_treats_metric_error_inside_http_200_as_error(tmp_path):
    config = audit.load_config(write_config(tmp_path, deployment_filter=None))
    definitions = {
        "value": [make_definition("GeneratedTokens", "Azure OpenAI - Usage")]
    }
    payload = {
        "value": [
            {
                "name": {"value": "GeneratedTokens"},
                "errorCode": "BadRequest",
                "errorMessage": "Aggregation is unsupported",
                "timeseries": [],
            }
        ]
    }

    result = audit.collect_metrics(
        config, FakeMetricsClient(definitions, {"GeneratedTokens": payload})
    )

    inventory = result.inventory[0]
    assert inventory["query_status"] == "error"
    assert "BadRequest" in inventory["error"]
    assert result.raw_metrics["GeneratedTokens"] == payload
    assert any("BadRequest" in message for message in result.diagnostics)


def test_collect_metrics_records_returned_interval_and_series_cap(tmp_path):
    config = audit.load_config(write_config(tmp_path, max_series=1, deployment_filter=None))
    definitions = {
        "value": [
            make_definition(
                "AzureOpenAIRequests",
                "Azure OpenAI - HTTP Requests",
                dimensions=["StatusCode"],
            )
        ]
    }
    payload = metric_response("AzureOpenAIRequests", 3, status="200")
    payload["interval"] = "PT5M"
    payload["timespan"] = "2026-08-16T00:00:00Z/2026-08-16T01:00:00Z"

    result = audit.collect_metrics(
        config, FakeMetricsClient(definitions, {"AzureOpenAIRequests": payload})
    )

    inventory = result.inventory[0]
    assert inventory["requested_interval"] == "PT1M"
    assert inventory["returned_interval"] == "PT5M"
    assert inventory["series_count"] == 1
    assert inventory["series_cap_reached"] is True
    diagnostic_text = "\n".join(result.diagnostics).lower()
    assert "adjusted" in diagnostic_text
    assert "may be truncated" in diagnostic_text


def test_collect_metrics_warns_when_both_request_families_have_data(tmp_path):
    config = audit.load_config(write_config(tmp_path, deployment_filter=None))
    definitions = {
        "value": [
            make_definition("AzureOpenAIRequests", "Azure OpenAI - HTTP Requests"),
            make_definition("ModelRequests", "Models - HTTP Requests"),
        ]
    }
    client = FakeMetricsClient(
        definitions,
        {
            "AzureOpenAIRequests": metric_response("AzureOpenAIRequests", 10),
            "ModelRequests": metric_response("ModelRequests", 10),
        },
    )

    result = audit.collect_metrics(config, client)

    assert any("do not sum" in message.lower() for message in result.diagnostics)


def test_diagnostics_keep_status_totals_separate_by_metric_family(tmp_path):
    config = audit.load_config(write_config(tmp_path, deployment_filter=None))
    definitions = {
        "value": [
            make_definition(
                "AzureOpenAIRequests", "Azure OpenAI - HTTP Requests", dimensions=["StatusCode"]
            ),
            make_definition("ModelRequests", "Models - HTTP Requests", dimensions=["StatusCode"]),
        ]
    }
    client = FakeMetricsClient(
        definitions,
        {
            "AzureOpenAIRequests": metric_response("AzureOpenAIRequests", 2, status="429"),
            "ModelRequests": metric_response("ModelRequests", 2, status="429"),
        },
    )

    result = audit.collect_metrics(config, client)
    diagnostic_text = "\n".join(result.diagnostics)

    assert "family=azure_openai metric=AzureOpenAIRequests: 2" in diagnostic_text
    assert "family=models metric=ModelRequests: 2" in diagnostic_text
    assert "HTTP 429 request count: 4" not in diagnostic_text


def test_write_report_creates_all_outputs_and_redacts_raw_ids(tmp_path):
    config = audit.load_config(write_config(tmp_path, deployment_filter=None))
    definitions = {
        "id": "/subscriptions/private-sub/providers/Microsoft.Insights/metricDefinitions",
        "value": [
            make_definition(
                "AzureOpenAIRequests",
                "Azure OpenAI - HTTP Requests",
                dimensions=["StatusCode"],
            )
        ],
    }
    client = FakeMetricsClient(
        definitions,
        {"AzureOpenAIRequests": metric_response("AzureOpenAIRequests", 2, status="429")},
    )
    result = audit.collect_metrics(config, client)

    report_dir = audit.write_report(result, tmp_path / "report")

    expected = {
        "usage_by_minute.csv",
        "summary.csv",
        "all_metrics.csv",
        "requests_by_status.csv",
        "token_usage.csv",
        "latency_capacity.csv",
        "content_safety.csv",
        "metric_inventory.csv",
        "diagnostics.txt",
        "run_info.json",
    }
    assert expected.issubset({path.name for path in report_dir.iterdir()})
    raw_text = "\n".join(path.read_text(encoding="utf-8") for path in (report_dir / "raw").rglob("*.json"))
    assert "private-sub" not in raw_text
    assert "<redacted>" in raw_text
    assert "429" in (report_dir / "diagnostics.txt").read_text(encoding="utf-8")


def test_minute_usage_rows_exposes_rpm_tpm_status_and_cache_fields():
    rows = [
        {"time_utc": "2026-08-17T04:23:10Z", "family": "azure_openai", "group": "requests", "metric_name": "AzureOpenAIRequests", "ModelDeploymentName": "dep", "ModelName": "gpt", "StatusCode": "200", "total": 8},
        {"time_utc": "2026-08-17T04:23:40Z", "family": "azure_openai", "group": "requests", "metric_name": "AzureOpenAIRequests", "ModelDeploymentName": "dep", "ModelName": "gpt", "StatusCode": "429", "total": 2},
        {"time_utc": "2026-08-17T04:23:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "ProcessedPromptTokens", "ModelDeploymentName": "dep", "ModelName": "gpt", "total": 100},
        {"time_utc": "2026-08-17T04:23:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "GeneratedTokens", "ModelDeploymentName": "dep", "ModelName": "gpt", "total": 25},
        {"time_utc": "2026-08-17T04:23:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "TokenTransaction", "ModelDeploymentName": "dep", "ModelName": "gpt", "total": 125},
        {"time_utc": "2026-08-17T04:23:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "cacheReadInputTokens", "ModelDeploymentName": "dep", "ModelName": "gpt", "total": 60},
        {"time_utc": "2026-08-17T04:23:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "ephemeral5mInputTokens", "ModelDeploymentName": "dep", "ModelName": "gpt", "total": 12},
        {"time_utc": "2026-08-17T04:23:00Z", "family": "azure_openai", "group": "token_usage", "metric_name": "ephemeral1hInputTokens", "ModelDeploymentName": "dep", "ModelName": "gpt", "total": 8},
    ]

    minute = audit._minute_usage_rows(rows)[0]

    assert minute["minute_utc"] == "2026-08-17T04:23:00Z"
    assert minute["rpm"] == 10
    assert minute["successful_requests"] == 8
    assert minute["request_429"] == 2
    assert minute["input_tpm"] == 100
    assert minute["output_tpm"] == 25
    assert minute["total_tpm"] == 125
    assert minute["cache_read_input_tpm"] == 60
    assert minute["cache_write_5m_input_tpm"] == 12
    assert minute["cache_write_1h_input_tpm"] == 8


def test_summary_separates_families_and_reconciles_requests_and_tokens():
    rows = [
        {"family": "azure_openai", "group": "requests", "metric_name": "AzureOpenAIRequests", "unit": "Count", "ModelDeploymentName": "dep", "ModelName": "gpt", "ModelVersion": "1", "Region": "eastus", "StatusCode": "200", "total": 8},
        {"family": "azure_openai", "group": "requests", "metric_name": "AzureOpenAIRequests", "unit": "Count", "ModelDeploymentName": "dep", "ModelName": "gpt", "ModelVersion": "1", "Region": "eastus", "StatusCode": "429", "total": 2},
        {"family": "azure_openai", "group": "token_usage", "metric_name": "ProcessedPromptTokens", "unit": "Count", "ModelDeploymentName": "dep", "ModelName": "gpt", "ModelVersion": "1", "Region": "eastus", "total": 100},
        {"family": "azure_openai", "group": "token_usage", "metric_name": "GeneratedTokens", "unit": "Count", "ModelDeploymentName": "dep", "ModelName": "gpt", "ModelVersion": "1", "Region": "eastus", "total": 50},
        {"family": "azure_openai", "group": "token_usage", "metric_name": "TokenTransaction", "unit": "Count", "ModelDeploymentName": "dep", "ModelName": "gpt", "ModelVersion": "1", "Region": "eastus", "total": 150},
        {"family": "models", "group": "requests", "metric_name": "ModelRequests", "unit": "Count", "ModelDeploymentName": "dep", "ModelName": "gpt", "ModelVersion": "1", "Region": "eastus", "StatusCode": "200", "total": 10},
    ]

    summaries = audit._summary_rows(rows)

    assert len(summaries) == 2
    azure = next(row for row in summaries if row["family"] == "azure_openai")
    models = next(row for row in summaries if row["family"] == "models")
    assert azure["request_total"] == 10
    assert azure["request_success"] == 8
    assert azure["request_429"] == 2
    assert azure["request_4xx"] == 0
    assert azure["input_tokens"] == 100
    assert azure["output_tokens"] == 50
    assert azure["total_tokens"] == 150
    assert models["request_total"] == 10
    assert "AzureOpenAIRequests" in azure["source_metrics"]


def test_summary_keeps_cache_price_categories_separate():
    rows = [
        {"family": "models", "group": "token_usage", "metric_name": "cacheReadInputTokens", "ModelDeploymentName": "dep", "total": 10},
        {"family": "models", "group": "token_usage", "metric_name": "ephemeral1hInputTokens", "ModelDeploymentName": "dep", "total": 20},
        {"family": "models", "group": "token_usage", "metric_name": "ephemeral5mInputTokens", "ModelDeploymentName": "dep", "total": 30},
    ]

    summary = audit._summary_rows(rows)[0]

    assert summary["cache_read_input_tokens"] == 10
    assert summary["cache_write_1h_input_tokens"] == 20
    assert summary["cache_write_5m_input_tokens"] == 30
    assert summary["cached_tokens"] is None


def test_summary_includes_window_operational_metrics_and_named_provider_usage(tmp_path):
    config = audit.load_config(write_config(tmp_path))
    rows = [
        {"family": "azure_openai", "group": "requests", "metric_name": "AzureOpenAIRequests", "ModelDeploymentName": "dep", "StatusCode": "200", "IsSpillover": "true", "ServiceTierRequest": "Standard", "ServiceTierResponse": "Priority", "total": 4},
        {"family": "azure_openai", "group": "latency_capacity", "metric_name": "AzureOpenAIAvailabilityRate", "ModelDeploymentName": "dep", "unit": "Percent", "average": 99.5, "minimum": 99.0, "maximum": 100.0, "count": 10},
        {"family": "azure_openai", "group": "latency_capacity", "metric_name": "AzureOpenAITTLTInMS", "ModelDeploymentName": "dep", "unit": "MilliSeconds", "average": 120.0, "minimum": 80.0, "maximum": 200.0, "count": 10},
        {"family": "azure_openai", "group": "latency_capacity", "metric_name": "AzureOpenAITokenPerSecond", "ModelDeploymentName": "dep", "unit": "CountPerSecond", "average": 40.0, "minimum": 20.0, "maximum": 60.0, "count": 10},
        {"family": "azure_openai", "group": "latency_capacity", "metric_name": "AzureOpenAICacheMatchRate", "ModelDeploymentName": "dep", "unit": "Percent", "average": 70.0, "minimum": 60.0, "maximum": 80.0, "count": 10},
        {"family": "azure_openai", "group": "latency_capacity", "metric_name": "AzureOpenAIProvisionedManagedUtilizationV2", "ModelDeploymentName": "dep", "unit": "Percent", "average": 30.0, "minimum": 10.0, "maximum": 50.0, "count": 10},
        {"family": "azure_openai", "group": "token_usage", "metric_name": "FineTunedTrainingHours", "ModelDeploymentName": "dep", "unit": "Count", "total": 2},
    ]

    summary = audit._summary_rows(rows, config)[0]

    assert summary["start_time_utc"] == config.start_time_utc
    assert summary["end_time_utc"] == config.end_time_utc
    assert summary["requested_interval"] == "PT1M"
    assert summary["spillover_requests"] == 4
    assert "Standard->Priority:4" in summary["service_tier_transitions"]
    assert "AzureOpenAIAvailabilityRate" in summary["availability_metrics"]
    assert "AzureOpenAITTLTInMS" in summary["latency_metrics"]
    assert "AzureOpenAITokenPerSecond" in summary["throughput_metrics"]
    assert "AzureOpenAICacheMatchRate" in summary["cache_match_rate_metrics"]
    assert "AzureOpenAIProvisionedManagedUtilizationV2" in summary["utilization_metrics"]
    assert "FineTunedTrainingHours=2" in summary["provider_specific_usage_metrics"]


def test_diagnostics_flag_spillover_tier_transition_and_token_mismatch():
    rows = [
        {"family": "azure_openai", "group": "requests", "metric_name": "AzureOpenAIRequests", "ModelDeploymentName": "dep", "StatusCode": "200", "IsSpillover": "true", "ServiceTierRequest": "Standard", "ServiceTierResponse": "Priority", "total": 4},
        {"family": "azure_openai", "group": "token_usage", "metric_name": "ProcessedPromptTokens", "ModelDeploymentName": "dep", "total": 100},
        {"family": "azure_openai", "group": "token_usage", "metric_name": "GeneratedTokens", "ModelDeploymentName": "dep", "total": 50},
        {"family": "azure_openai", "group": "token_usage", "metric_name": "TokenTransaction", "ModelDeploymentName": "dep", "total": 120},
    ]

    diagnostics = "\n".join(audit._build_diagnostics(rows, []))

    assert "Spillover observed" in diagnostics
    assert "Standard -> Priority" in diagnostics
    assert "Token reconciliation mismatch" in diagnostics


def test_write_report_rejects_nonempty_destination(tmp_path):
    destination = tmp_path / "report"
    destination.mkdir()
    (destination / "old.txt").write_text("old", encoding="utf-8")
    result = audit.CollectionResult(
        config=audit.load_config(write_config(tmp_path)),
        definitions_payload={"value": []},
        inventory=[],
        rows=[],
        diagnostics=[],
        raw_metrics={},
    )

    with pytest.raises(audit.ConfigError, match="not empty"):
        audit.write_report(result, destination)


def test_run_info_labels_requested_interval_and_cap_adjustments(tmp_path):
    result = audit.CollectionResult(
        config=audit.load_config(write_config(tmp_path)),
        definitions_payload={"value": []},
        inventory=[
            {
                "metric_name": "AzureOpenAIRequests",
                "included": True,
                "query_status": "success",
                "retry_count": 1,
                "requested_interval": "PT1M",
                "returned_interval": "PT5M",
                "series_cap_reached": True,
            }
        ],
        rows=[],
        diagnostics=[],
        raw_metrics={},
    )

    report_dir = audit.write_report(result, tmp_path / "run-info-report")
    run_info = json.loads((report_dir / "run_info.json").read_text(encoding="utf-8"))

    assert run_info["requested_interval"] == "PT1M"
    assert run_info["requested_intervals"] == ["PT1M"]
    assert run_info["usage_interval"] == "PT1M"
    assert "interval" not in run_info
    assert run_info["interval_adjustments"] == [
        {"metric_name": "AzureOpenAIRequests", "returned_interval": "PT5M"}
    ]
    assert run_info["series_cap_reached_metrics"] == ["AzureOpenAIRequests"]


def test_build_credential_rejects_missing_service_principal_environment(tmp_path):
    config = audit.load_config(
        write_config(tmp_path, authentication={"mode": "service-principal"})
    )

    with pytest.raises(audit.ConfigError, match="AZURE_TENANT_ID"):
        audit.build_credential(config, environ={})


def test_main_returns_two_for_invalid_configuration(tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_text("{}", encoding="utf-8")

    exit_code = audit.main(["--config", str(path), "--validate-config"])

    assert exit_code == 2
    assert "Configuration error" in capsys.readouterr().err


def test_customer_package_has_runner_docs_and_valid_example_config():
    expected = {
        "foundry-usage",
        "foundry-usage.cmd",
        "foundry_usage.py",
        "run-audit.sh",
        "config.example.json",
        "requirements.txt",
        "README.md",
    }

    assert expected.issubset({path.name for path in PACKAGE_DIR.iterdir()})
    config = audit.load_config(PACKAGE_DIR / "config.example.json")
    assert config.account_name == "your-foundry-account"

    runner = (PACKAGE_DIR / "run-audit.sh").read_text(encoding="utf-8")
    assert runner.startswith("#!/usr/bin/env bash\nset -euo pipefail")
    assert "az login" not in runner
    assert "azure_foundry_metrics_audit.py" in runner
    assert "import ensurepip" in runner
    assert "python3-venv" in runner
    assert "sys.version_info < (3, 10)" in runner
    assert '"$VENV_DIR/bin/python" -m pip --version' in runner

    requirements = (PACKAGE_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert "azure-identity" in requirements
    assert "openpyxl" in requirements

    combined = "\n".join(
        (PACKAGE_DIR / name).read_text(encoding="utf-8")
        for name in expected
    )
    assert "AZURE_CLIENT_SECRET=" not in combined


def test_customer_zip_matches_package_and_preserves_runner_mode():
    configured_archive = os.environ.get("FOUNDRY_USAGE_ARCHIVE")
    archive_path = (
        Path(configured_archive)
        if configured_archive
        else PACKAGE_DIR.parent / "azure-foundry-metrics-audit.zip"
    )
    if not archive_path.is_file():
        pytest.skip("distribution ZIP is not part of a source checkout")

    import zipfile

    with zipfile.ZipFile(archive_path) as archive:
        members = {item.filename: item for item in archive.infolist()}
        roots = {PurePosixPath(name).parts[0] for name in members}
        assert roots == {"foundry-usage"}
        archive_root = roots.pop()
        excluded_parts = {
            ".git",
            ".pytest_cache",
            ".venv",
            ".venv-windows",
            "__pycache__",
            "outputs",
        }
        expected_files = {
            f"{archive_root}/{path.relative_to(PACKAGE_DIR).as_posix()}"
            for path in PACKAGE_DIR.rglob("*")
            if path.is_file()
            and not excluded_parts.intersection(path.relative_to(PACKAGE_DIR).parts)
            and path.suffix != ".pyc"
        }
        assert set(members) == expected_files
        assert f"{archive_root}/excel_report.py" in members
        assert all(
            "__pycache__" not in name
            and ".venv" not in name
            and ".git/" not in name
            for name in members
        )
        for member_name in expected_files:
            relative = PurePosixPath(member_name).relative_to(archive_root)
            source = PACKAGE_DIR.joinpath(*relative.parts)
            assert archive.read(member_name) == source.read_bytes()
        runner = members[f"{archive_root}/run-audit.sh"]
        assert ((runner.external_attr >> 16) & 0o777) == 0o755
        app_runner = members[f"{archive_root}/foundry-usage"]
        assert ((app_runner.external_attr >> 16) & 0o777) == 0o755
