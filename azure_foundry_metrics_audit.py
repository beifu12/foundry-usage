#!/usr/bin/env python3
"""Collect Azure Foundry/Azure OpenAI platform metrics through ARM REST APIs."""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping


API_VERSION = "2023-10-01"
RESOURCE_SCOPE = "https://management.azure.com/.default"

SECRET_KEYS = {
    "accesstoken",
    "authorization",
    "clientsecret",
    "token",
    "refreshtoken",
    "subscriptionid",
    "tenantid",
}

LEGACY_OPENAI_METRICS = {
    "BlockedCalls",
    "ClientErrors",
    "DataIn",
    "DataOut",
    "Latency",
    "Ratelimit",
    "ServerErrors",
    "SuccessRate",
    "SuccessfulCalls",
    "TotalCalls",
    "TotalErrors",
}

DEPRECATED_REPLACEMENTS = {
    "AzureOpenAIProvisionedManagedUtilization": "AzureOpenAIProvisionedManagedUtilizationV2",
}

DIAGNOSTIC_DIMENSION_ORDER = (
    "ModelDeploymentName",
    "ModelName",
    "ModelVersion",
    "StatusCode",
    "ApiName",
    "OperationName",
    "StreamType",
    "IsSpillover",
    "ServiceTierRequest",
    "ServiceTierResponse",
    "Region",
    "FeatureName",
    "UsageChannel",
    "Category",
    "Severity",
    "TextType",
    "EventType",
    "ContextLength",
)


class ConfigError(ValueError):
    """Raised when the audit configuration is unsafe or incomplete."""


@dataclass(frozen=True)
class AuditConfig:
    resource_id: str
    account_name: str
    start_time_utc: str
    end_time_utc: str
    interval: str = "PT1H"
    deployment_filter: str | None = None
    auth_mode: str = "auto"
    managed_identity_client_id: str | None = None
    output_dir: str | None = None
    include_all_active_metrics: bool = False
    include_metrics: frozenset[str] = field(default_factory=frozenset)
    exclude_metrics: frozenset[str] = field(default_factory=frozenset)
    max_series: int = 10000


@dataclass(frozen=True)
class MetricDefinition:
    name: str
    display_name: str
    category: str
    unit: str
    primary_aggregation: str
    supported_aggregations: tuple[str, ...]
    dimensions: tuple[str, ...]
    time_grains: tuple[str, ...]


@dataclass(frozen=True)
class MetricSelection:
    included: bool
    group: str
    family: str
    reason: str


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    payload: dict[str, Any]
    headers: Mapping[str, str]


class ArmApiError(RuntimeError):
    def __init__(self, status_code: int, payload: dict[str, Any]):
        self.status_code = status_code
        self.payload = payload
        error = payload.get("error") if isinstance(payload, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        super().__init__(f"ARM request failed with HTTP {status_code}: {message or 'unknown error'}")


@dataclass
class CollectionResult:
    config: AuditConfig
    definitions_payload: dict[str, Any]
    inventory: list[dict[str, Any]]
    rows: list[dict[str, Any]]
    diagnostics: list[str]
    raw_metrics: dict[str, dict[str, Any]]


def _parse_utc(value: str, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ConfigError(f"{field_name} must be an ISO 8601 UTC timestamp ending in Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ConfigError(f"{field_name} is not a valid ISO 8601 UTC timestamp") from exc
    if parsed.tzinfo != timezone.utc:
        raise ConfigError(f"{field_name} must use UTC")
    return parsed


def _iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_config(path: str | Path) -> AuditConfig:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Unable to read valid JSON configuration: {exc}") from exc
    if not isinstance(payload, dict):
        raise ConfigError("Configuration root must be a JSON object")

    resource_id = str(payload.get("resource_id", "")).strip().rstrip("/")
    if not resource_id:
        subscription_id = str(payload.get("subscription_id", "")).strip()
        resource_group = str(payload.get("resource_group", "")).strip()
        account_name = str(payload.get("account_name", "")).strip()
        if not all((subscription_id, resource_group, account_name)):
            raise ConfigError(
                "Provide resource_id or subscription_id, resource_group, and account_name"
            )
        resource_id = (
            f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}/"
            f"providers/Microsoft.CognitiveServices/accounts/{account_name}"
        )

    resource_match = re.search(
        r"^/subscriptions/[^/]+/resourceGroups/[^/]+/"
        r"providers/Microsoft\.CognitiveServices/accounts/([^/]+)$",
        resource_id,
        flags=re.IGNORECASE,
    )
    if not resource_match:
        raise ConfigError(
            "resource_id must start with /subscriptions/ and identify a "
            "Microsoft.CognitiveServices/accounts resource, not a project"
        )
    account_name = resource_match.group(1)

    start_value = payload.get("start_time_utc")
    end_value = payload.get("end_time_utc")
    if start_value and end_value:
        start = _parse_utc(str(start_value), "start_time_utc")
        end = _parse_utc(str(end_value), "end_time_utc")
    elif payload.get("lookback_hours") is not None:
        try:
            lookback_hours = float(payload["lookback_hours"])
        except (TypeError, ValueError) as exc:
            raise ConfigError("lookback_hours must be a positive number") from exc
        if lookback_hours <= 0:
            raise ConfigError("lookback_hours must be a positive number")
        end = datetime.now(timezone.utc).replace(microsecond=0)
        start = end - timedelta(hours=lookback_hours)
    else:
        raise ConfigError("Provide start_time_utc/end_time_utc or lookback_hours")
    if start >= end:
        raise ConfigError("start_time_utc must be earlier than end_time_utc")

    interval = str(payload.get("interval", "PT1H"))
    if not re.fullmatch(r"(?:PT(?:\d+H)?(?:\d+M)?|P\d+D)", interval):
        raise ConfigError("interval must be an ISO 8601 duration such as PT1M, PT1H, or P1D")

    authentication = payload.get("authentication", {})
    if isinstance(authentication, str):
        auth_mode = authentication
        managed_identity_client_id = None
    elif isinstance(authentication, dict):
        auth_mode = str(authentication.get("mode", "auto"))
        managed_identity_client_id = authentication.get("managed_identity_client_id")
    else:
        raise ConfigError("authentication must be a mode string or JSON object")
    if auth_mode not in {"auto", "service-principal", "managed-identity", "device-code", "azure-cli"}:
        raise ConfigError(
            "authentication.mode must be auto, service-principal, managed-identity, device-code, or azure-cli"
        )

    try:
        max_series = int(payload.get("max_series", 10000))
    except (TypeError, ValueError) as exc:
        raise ConfigError("max_series must be an integer between 1 and 10000") from exc
    if not 1 <= max_series <= 10000:
        raise ConfigError("max_series must be between 1 and 10000")

    include_metrics = payload.get("include_metrics", [])
    exclude_metrics = payload.get("exclude_metrics", [])
    if not isinstance(include_metrics, list):
        raise ConfigError("include_metrics must be a JSON array of metric names")
    if not isinstance(exclude_metrics, list):
        raise ConfigError("exclude_metrics must be a JSON array of metric names")

    return AuditConfig(
        resource_id=resource_id,
        account_name=account_name,
        start_time_utc=_iso_utc(start),
        end_time_utc=_iso_utc(end),
        interval=interval,
        deployment_filter=payload.get("deployment_filter") or None,
        auth_mode=auth_mode,
        managed_identity_client_id=managed_identity_client_id,
        output_dir=payload.get("output_dir") or None,
        include_all_active_metrics=bool(payload.get("include_all_active_metrics", False)),
        include_metrics=frozenset(str(item) for item in include_metrics),
        exclude_metrics=frozenset(str(item) for item in exclude_metrics),
        max_series=max_series,
    )


def parse_metric_definitions(payload: dict[str, Any]) -> list[MetricDefinition]:
    definitions: list[MetricDefinition] = []
    for item in payload.get("value", []):
        name_object = item.get("name") or {}
        name = str(name_object.get("value", "")).strip()
        if not name:
            continue
        aggregations = tuple(
            str(value) for value in (item.get("supportedAggregationTypes") or []) if value
        )
        primary = str(item.get("primaryAggregationType") or "Average")
        if not aggregations:
            aggregations = (primary,)
        definitions.append(
            MetricDefinition(
                name=name,
                display_name=str(name_object.get("localizedValue") or name),
                category=str(item.get("category") or "Uncategorized"),
                unit=str(item.get("unit") or "Unspecified"),
                primary_aggregation=primary,
                supported_aggregations=aggregations,
                dimensions=tuple(
                    str(dimension.get("value"))
                    for dimension in (item.get("dimensions") or [])
                    if dimension.get("value")
                ),
                time_grains=tuple(
                    str(availability.get("timeGrain"))
                    for availability in (item.get("metricAvailabilities") or [])
                    if availability.get("timeGrain")
                ),
            )
        )
    return definitions


def _metric_family(definition: MetricDefinition) -> str:
    category = definition.category.lower()
    name = definition.name.lower()
    if "contentsafety" in category or name.startswith("rai"):
        return "content_safety"
    if category.startswith("models"):
        return "models"
    if category.startswith("azure openai"):
        return "azure_openai"
    if name in {
        "generatedtokens",
        "processedprompttokens",
        "tokentransaction",
        "activetokens",
        "audiocompletiontokens",
        "audioprompttokens",
        "realtimeusagetime",
        "finetunedtraininghours",
    }:
        return "azure_openai"
    return "other"


def _metric_group(definition: MetricDefinition) -> str:
    combined = f"{definition.name} {definition.category}".lower()
    metric_name = definition.name.lower()
    if "contentsafety" in combined or definition.name.lower().startswith("rai"):
        return "content_safety"
    if "availability" in metric_name:
        return "latency_capacity"
    if "request" in combined:
        return "requests"
    if any(word in combined for word in ("availability", "latency", "time to", "timebetween", "timetolast", "tokenpersecond", "tokenspersecond")):
        return "latency_capacity"
    if any(word in combined for word in ("utilization", "cachematchrate", "capacity", "throughput")):
        return "latency_capacity"
    if "token" in combined or "usage" in definition.category.lower() or "traininghours" in combined:
        return "token_usage"
    return "other"


def classify_metric(
    definition: MetricDefinition,
    config: AuditConfig | None = None,
) -> MetricSelection:
    family = _metric_family(definition)
    group = _metric_group(definition)
    include_metrics = config.include_metrics if config else frozenset()
    exclude_metrics = config.exclude_metrics if config else frozenset()

    if definition.name in exclude_metrics:
        return MetricSelection(False, group, family, "explicitly excluded")
    if definition.name in include_metrics:
        return MetricSelection(True, group, family, "explicitly included")
    if definition.name in LEGACY_OPENAI_METRICS:
        return MetricSelection(False, group, family, "legacy metric not recommended for Azure OpenAI")
    if definition.name in DEPRECATED_REPLACEMENTS:
        return MetricSelection(
            False,
            group,
            family,
            f"deprecated; use {DEPRECATED_REPLACEMENTS[definition.name]}",
        )
    if family in {"azure_openai", "models", "content_safety"}:
        return MetricSelection(True, group, family, f"relevant {family} metric")
    if config and config.include_all_active_metrics:
        return MetricSelection(True, group, family, "included by include_all_active_metrics")
    return MetricSelection(False, group, family, "unrelated service metric")


def _select_aggregations(definition: MetricDefinition) -> tuple[str, ...]:
    supported = set(definition.supported_aggregations)
    if _metric_group(definition) == "latency_capacity" or definition.unit.lower() in {
        "milliseconds",
        "percent",
    }:
        wanted = tuple(
            aggregation
            for aggregation in ("Average", "Minimum", "Maximum")
            if aggregation in supported
        )
        if wanted:
            return wanted
    if "Total" in supported:
        return ("Total",)
    if definition.primary_aggregation in supported:
        return (definition.primary_aggregation,)
    return (definition.supported_aggregations[0],)


def _escape_odata(value: str) -> str:
    return value.replace("'", "''")


def metric_query_interval(
    definition: MetricDefinition,
    config: AuditConfig,
) -> str:
    preferred = (
        "PT1M"
        if _metric_group(definition) in {"requests", "token_usage"}
        else config.interval
    )
    if not definition.time_grains or preferred in definition.time_grains:
        return preferred
    if config.interval in definition.time_grains:
        return config.interval
    return definition.time_grains[0]


def split_metric_windows(
    start_time_utc: str,
    end_time_utc: str,
    interval: str,
) -> list[tuple[str, str]]:
    start = _parse_utc(start_time_utc, "start_time_utc")
    end = _parse_utc(end_time_utc, "end_time_utc")
    maximum = timedelta(days=7 if interval == "PT1M" else 30)
    windows: list[tuple[str, str]] = []
    cursor = start
    while cursor < end:
        window_end = min(cursor + maximum, end)
        windows.append((_iso_utc(cursor), _iso_utc(window_end)))
        cursor = window_end
    return windows


def build_metric_query(
    definition: MetricDefinition,
    config: AuditConfig,
    *,
    start_time_utc: str | None = None,
    end_time_utc: str | None = None,
    interval: str | None = None,
) -> dict[str, str]:
    filters: list[str] = []
    supported = set(definition.dimensions)
    for dimension in DIAGNOSTIC_DIMENSION_ORDER:
        if dimension not in supported:
            continue
        if dimension == "ModelDeploymentName" and config.deployment_filter:
            filters.append(
                f"ModelDeploymentName eq '{_escape_odata(config.deployment_filter)}'"
            )
        else:
            filters.append(f"{dimension} eq '*'")

    query = {
        "api-version": API_VERSION,
        "timespan": (
            f"{start_time_utc or config.start_time_utc}/"
            f"{end_time_utc or config.end_time_utc}"
        ),
        "interval": interval or metric_query_interval(definition, config),
        "metricnames": definition.name,
        "aggregation": ",".join(_select_aggregations(definition)),
        "ValidateDimensions": "true",
        "AutoAdjustTimegrain": "true",
    }
    if filters:
        query["$filter"] = " and ".join(filters)
        query["top"] = str(config.max_series)
    return query


def normalize_metric_response(
    definition: MetricDefinition,
    payload: dict[str, Any],
) -> list[dict[str, Any]]:
    selection = classify_metric(definition)
    rows: list[dict[str, Any]] = []
    for metric in payload.get("value", []):
        for series in metric.get("timeseries", []) or []:
            dimensions = {
                str(metadata.get("name", {}).get("value")): metadata.get("value")
                for metadata in (series.get("metadatavalues") or [])
                if metadata.get("name", {}).get("value")
            }
            for point in series.get("data", []) or []:
                values = {
                    "total": point.get("total"),
                    "average": point.get("average"),
                    "minimum": point.get("minimum"),
                    "maximum": point.get("maximum"),
                    "count": point.get("count"),
                }
                if all(value is None for value in values.values()):
                    continue
                row: dict[str, Any] = {
                    "metric_name": definition.name,
                    "metric_display_name": definition.display_name,
                    "category": definition.category,
                    "family": selection.family,
                    "group": selection.group,
                    "unit": definition.unit,
                    "time_utc": point.get("timeStamp"),
                    **values,
                    **dimensions,
                }
                rows.append(row)
    return rows


def sanitize_for_output(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if normalized_key in SECRET_KEYS:
                sanitized[key] = "<redacted>"
            else:
                sanitized[key] = sanitize_for_output(item)
        return sanitized
    if isinstance(value, list):
        return [sanitize_for_output(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_for_output(item) for item in value)
    if isinstance(value, str):
        return re.sub(
            r"(?i)(/subscriptions/)[^/]+",
            r"\1<redacted>",
            value,
        )
    return value


def _default_transport(
    url: str,
    headers: Mapping[str, str],
    params: Mapping[str, str],
    timeout: float,
) -> HttpResponse:
    query_string = urllib.parse.urlencode(params, safe="',()", quote_via=urllib.parse.quote)
    request = urllib.request.Request(
        f"{url}?{query_string}",
        headers=dict(headers),
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            payload = json.loads(body) if body else {}
            return HttpResponse(response.status, payload, dict(response.headers.items()))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            payload = {"error": {"message": body or "non-JSON HTTP error"}}
        return HttpResponse(exc.code, payload, dict(exc.headers.items()) if exc.headers else {})
    except urllib.error.URLError as exc:
        raise ArmApiError(0, {"error": {"message": str(exc.reason)}}) from exc


class ArmMetricsClient:
    """Authenticated, retrying reader for Azure Resource Manager JSON endpoints."""

    RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504, 529}

    def __init__(
        self,
        credential: Any,
        *,
        transport: Callable[[str, Mapping[str, str], Mapping[str, str], float], HttpResponse]
        | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] | None = None,
        max_attempts: int = 5,
        timeout: float = 60.0,
    ):
        self.credential = credential
        self.transport = transport or _default_transport
        self.sleep = sleep
        self.jitter = jitter or (lambda: random.uniform(0.0, 0.25))
        self.max_attempts = max_attempts
        self.timeout = timeout
        self.retry_count = 0

    def get_json(self, url: str, params: Mapping[str, str]) -> dict[str, Any]:
        for attempt in range(self.max_attempts):
            token = self.credential.get_token(RESOURCE_SCOPE).token
            response = self.transport(
                url,
                {
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "User-Agent": "azure-foundry-metrics-audit/1.0",
                },
                params,
                self.timeout,
            )
            if 200 <= response.status_code < 300:
                return response.payload
            if (
                response.status_code in self.RETRYABLE_STATUS_CODES
                and attempt + 1 < self.max_attempts
            ):
                self.retry_count += 1
                retry_after = response.headers.get("Retry-After") or response.headers.get(
                    "retry-after"
                )
                try:
                    delay = float(retry_after) if retry_after is not None else 2**attempt + self.jitter()
                except ValueError:
                    delay = 2**attempt + self.jitter()
                self.sleep(min(max(delay, 0.0), 30.0))
                continue
            raise ArmApiError(response.status_code, response.payload)
        raise ArmApiError(0, {"error": {"message": "retry attempts exhausted"}})


def build_credential(
    config: AuditConfig,
    *,
    environ: Mapping[str, str] | None = None,
) -> Any:
    environment = dict(os.environ if environ is None else environ)
    try:
        from azure.identity import (
            AzureCliCredential,
            ClientSecretCredential,
            DeviceCodeCredential,
            ManagedIdentityCredential,
        )
    except ImportError as exc:
        raise ConfigError(
            "azure-identity is not installed; run pip install -r requirements.txt"
        ) from exc

    if config.auth_mode == "service-principal":
        required = ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET")
        missing = [name for name in required if not environment.get(name)]
        if missing:
            raise ConfigError(
                "Service-principal authentication requires " + ", ".join(missing)
            )
        return ClientSecretCredential(
            tenant_id=environment["AZURE_TENANT_ID"],
            client_id=environment["AZURE_CLIENT_ID"],
            client_secret=environment["AZURE_CLIENT_SECRET"],
        )
    if config.auth_mode == "azure-cli":
        return AzureCliCredential()
    if config.auth_mode == "device-code":
        return DeviceCodeCredential()
    if config.auth_mode == "managed-identity":
        return ManagedIdentityCredential(client_id=config.managed_identity_client_id)

    required = ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET")
    if all(environment.get(name) for name in required):
        return ClientSecretCredential(
            tenant_id=environment["AZURE_TENANT_ID"],
            client_id=environment["AZURE_CLIENT_ID"],
            client_secret=environment["AZURE_CLIENT_SECRET"],
        )
    return ManagedIdentityCredential(client_id=config.managed_identity_client_id)


def _inventory_row(
    definition: MetricDefinition,
    selection: MetricSelection,
) -> dict[str, Any]:
    return {
        "metric_name": definition.name,
        "display_name": definition.display_name,
        "category": definition.category,
        "family": selection.family,
        "group": selection.group,
        "unit": definition.unit,
        "primary_aggregation": definition.primary_aggregation,
        "supported_aggregations": ",".join(definition.supported_aggregations),
        "dimensions": ",".join(definition.dimensions),
        "time_grains": ",".join(definition.time_grains),
        "included": selection.included,
        "reason": selection.reason,
        "query_status": "pending" if selection.included else "excluded",
        "row_count": 0,
        "requested_interval": "",
        "returned_interval": "",
        "requested_timespan": "",
        "returned_timespan": "",
        "chunk_count": 0,
        "series_count": 0,
        "series_cap_reached": False,
        "retry_count": 0,
        "error": "",
    }


def _metric_payload_errors(payload: dict[str, Any]) -> list[tuple[str, str]]:
    errors: list[tuple[str, str]] = []
    for metric in payload.get("value", []) or []:
        if not isinstance(metric, dict):
            continue
        code = str(metric.get("errorCode") or "").strip()
        if code and code.lower() != "success":
            errors.append((code, str(metric.get("errorMessage") or "unspecified metric error")))
    return errors


def _series_count(payload: dict[str, Any]) -> int:
    return sum(
        len(metric.get("timeseries") or [])
        for metric in payload.get("value", []) or []
        if isinstance(metric, dict)
    )


def _status_count(rows: list[dict[str, Any]], predicate: Callable[[str], bool]) -> float:
    total = 0.0
    for row in rows:
        status = str(row.get("StatusCode") or "")
        value = row.get("total")
        if predicate(status) and isinstance(value, (int, float)):
            total += float(value)
    return total


def _build_diagnostics(
    rows: list[dict[str, Any]],
    inventory: list[dict[str, Any]],
    config: AuditConfig | None = None,
) -> list[str]:
    diagnostics = [
        "Boundary: Azure Monitor platform metrics are operational evidence, not Azure invoice line items."
    ]
    queried_rows = [item for item in inventory if item["query_status"] in {"success", "no_data"}]
    if not rows:
        diagnostics.append("No metric datapoints matched the configured resource and UTC time window.")
    if queried_rows and all(item["query_status"] == "no_data" for item in queried_rows):
        diagnostics.append("Every selected metric returned an empty time series; verify resource, deployment, and time window.")

    request_families = {
        row["family"]
        for row in rows
        if row.get("group") == "requests" and row.get("family") in {"azure_openai", "models"}
    }
    if request_families == {"azure_openai", "models"}:
        diagnostics.append(
            "Both Azure OpenAI and generic Models request families contain data; do not sum them because traffic may overlap."
        )
    elif request_families:
        diagnostics.append(
            "Request data was present only for metric family: "
            + ", ".join(sorted(request_families))
            + "."
        )

    request_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("group") != "requests":
            continue
        key = (str(row.get("family", "other")), str(row.get("metric_name", "unknown")))
        request_groups.setdefault(key, []).append(row)

    for (family, metric_name), request_rows in sorted(request_groups.items()):
        counts = {
            "429": _status_count(request_rows, lambda status: status == "429"),
            "4xx": _status_count(
                request_rows,
                lambda status: bool(re.fullmatch(r"4\d\d", status))
                or status.lower() == "clienterrors",
            ),
            "5xx": _status_count(
                request_rows,
                lambda status: bool(re.fullmatch(r"5\d\d", status))
                or status.lower() == "servererrors",
            ),
        }
        for status_class, count in counts.items():
            if count:
                diagnostics.append(
                    f"Observed HTTP {status_class} for family={family} "
                    f"metric={metric_name}: {count:g}."
                )

    spillover_groups: dict[tuple[str, str], float] = {}
    tier_mismatch_groups: dict[tuple[str, str, str, str], float] = {}
    for row in rows:
        if row.get("group") != "requests":
            continue
        value = row.get("total")
        if not isinstance(value, (int, float)):
            continue
        family_metric = (str(row.get("family", "other")), str(row.get("metric_name", "unknown")))
        if str(row.get("IsSpillover") or "").lower() in {"true", "1", "yes"}:
            spillover_groups[family_metric] = spillover_groups.get(family_metric, 0.0) + float(value)
        requested_tier = str(row.get("ServiceTierRequest") or "")
        returned_tier = str(row.get("ServiceTierResponse") or "")
        if requested_tier and returned_tier and requested_tier != returned_tier:
            key = (*family_metric, requested_tier, returned_tier)
            tier_mismatch_groups[key] = tier_mismatch_groups.get(key, 0.0) + float(value)
    for (family, metric_name), count in sorted(spillover_groups.items()):
        diagnostics.append(
            f"Spillover observed for family={family} metric={metric_name}: {count:g} requests."
        )
    for (family, metric_name, requested, returned), count in sorted(tier_mismatch_groups.items()):
        diagnostics.append(
            f"Service tier transition for family={family} metric={metric_name}: "
            f"{requested} -> {returned}, {count:g} requests."
        )

    if config and config.deployment_filter:
        dimension_metrics = {
            item["metric_name"]
            for item in inventory
            if "ModelDeploymentName" in str(item.get("dimensions", "")).split(",")
            and item.get("query_status") in {"success", "no_data"}
        }
        mismatched = {
            str(row.get("metric_name"))
            for row in rows
            if row.get("metric_name") in dimension_metrics
            and row.get("ModelDeploymentName") != config.deployment_filter
        }
        if mismatched:
            diagnostics.append(
                "Deployment-filter mismatch in returned rows for: " + ", ".join(sorted(mismatched)) + "."
            )

    for summary in _summary_rows(rows):
        input_tokens = summary.get("input_tokens")
        output_tokens = summary.get("output_tokens")
        total_tokens = summary.get("total_tokens")
        if all(isinstance(value, (int, float)) for value in (input_tokens, output_tokens, total_tokens)):
            component_total = float(input_tokens) + float(output_tokens)
            difference = abs(float(total_tokens) - component_total)
            if difference > max(1.0, abs(float(total_tokens)) * 0.01):
                diagnostics.append(
                    "Token reconciliation mismatch for "
                    f"family={summary['family']} deployment={summary['deployment'] or '<none>'}: "
                    f"total={float(total_tokens):g}, input+output={component_total:g}."
                )
    return diagnostics


def collect_metrics(config: AuditConfig, client: Any) -> CollectionResult:
    base_url = f"https://management.azure.com{config.resource_id}/providers/Microsoft.Insights"
    definitions_payload = client.get_json(
        f"{base_url}/metricDefinitions",
        {"api-version": API_VERSION},
    )
    definitions = parse_metric_definitions(definitions_payload)
    inventory: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    diagnostics: list[str] = []
    raw_metrics: dict[str, dict[str, Any]] = {}

    for definition in definitions:
        selection = classify_metric(definition, config)
        inventory_item = _inventory_row(definition, selection)
        inventory.append(inventory_item)
        if not selection.included:
            continue
        requested_interval = metric_query_interval(definition, config)
        windows = split_metric_windows(
            config.start_time_utc,
            config.end_time_utc,
            requested_interval,
        )
        inventory_item["requested_interval"] = requested_interval
        inventory_item["requested_timespan"] = (
            f"{config.start_time_utc}/{config.end_time_utc}"
        )
        inventory_item["chunk_count"] = len(windows)
        retries_before = int(getattr(client, "retry_count", 0))
        chunk_payloads: list[dict[str, Any]] = []
        definition_rows: list[dict[str, Any]] = []
        returned_intervals: set[str] = set()
        returned_timespans: list[str] = []
        error_labels: list[str] = []
        maximum_series = 0
        series_cap_reached = False

        for chunk_start, chunk_end in windows:
            query = build_metric_query(
                definition,
                config,
                start_time_utc=chunk_start,
                end_time_utc=chunk_end,
                interval=requested_interval,
            )
            try:
                payload = client.get_json(f"{base_url}/metrics", query)
                chunk_payloads.append(payload)
                returned_interval = str(payload.get("interval") or "")
                returned_timespan = str(payload.get("timespan") or "")
                if returned_interval:
                    returned_intervals.add(returned_interval)
                if returned_timespan:
                    returned_timespans.append(returned_timespan)
                series_count = _series_count(payload)
                maximum_series = max(maximum_series, series_count)
                series_cap_reached = series_cap_reached or bool(
                    "$filter" in query and series_count >= config.max_series
                )

                payload_errors = _metric_payload_errors(payload)
                if payload_errors:
                    codes = ",".join(sorted({code for code, _ in payload_errors}))
                    error_labels.append(f"Metric error: {codes}")
                    diagnostics.append(
                        f"Metric {definition.name} chunk {chunk_start}/{chunk_end} "
                        f"returned metric error {codes}; other chunks were retained."
                    )
                    continue
                definition_rows.extend(normalize_metric_response(definition, payload))
            except ArmApiError as exc:
                error_labels.append(f"HTTP {exc.status_code}")
                chunk_payloads.append(
                    {
                        "timespan": query["timespan"],
                        "status_code": exc.status_code,
                        "error": exc.payload.get(
                            "error", {"message": "unknown ARM error"}
                        ),
                    }
                )
                diagnostics.append(
                    f"Metric {definition.name} chunk {chunk_start}/{chunk_end} failed "
                    f"with HTTP {exc.status_code}; other chunks were retained."
                )

        rows.extend(definition_rows)
        raw_metrics[definition.name] = (
            chunk_payloads[0]
            if len(chunk_payloads) == 1
            else {"chunks": chunk_payloads}
        )
        inventory_item["retry_count"] = (
            int(getattr(client, "retry_count", 0)) - retries_before
        )
        inventory_item["returned_interval"] = ",".join(sorted(returned_intervals))
        inventory_item["returned_timespan"] = "|".join(returned_timespans)
        inventory_item["series_count"] = maximum_series
        inventory_item["series_cap_reached"] = series_cap_reached
        inventory_item["row_count"] = len(definition_rows)
        if error_labels and definition_rows:
            inventory_item["query_status"] = "partial"
        elif error_labels:
            inventory_item["query_status"] = "error"
        else:
            inventory_item["query_status"] = (
                "success" if definition_rows else "no_data"
            )
        inventory_item["error"] = "; ".join(sorted(set(error_labels)))
        if returned_intervals and returned_intervals != {requested_interval}:
            diagnostics.append(
                f"Metric {definition.name}: Azure adjusted interval from "
                f"{requested_interval} to {','.join(sorted(returned_intervals))}."
            )
        if series_cap_reached:
            diagnostics.append(
                f"Metric {definition.name}: a chunk returned {maximum_series} series, "
                f"reaching max_series={config.max_series}; results may be truncated."
            )

    retry_count = int(getattr(client, "retry_count", 0))
    if retry_count:
        diagnostics.append(f"ARM requests required {retry_count} automatic retries.")
    diagnostics.extend(_build_diagnostics(rows, inventory, config))
    return CollectionResult(
        config=config,
        definitions_payload=definitions_payload,
        inventory=inventory,
        rows=rows,
        diagnostics=diagnostics,
        raw_metrics=raw_metrics,
    )


BASE_ROW_FIELDS = [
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
]


def _write_csv(path: Path, rows: list[dict[str, Any]], preferred_fields: list[str]) -> None:
    extra_fields = sorted(
        {key for row in rows for key in row.keys() if key not in preferred_fields}
    )
    fieldnames = preferred_fields + extra_fields
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


REQUEST_SUMMARY_FIELDS = (
    "request_total",
    "request_success",
    "request_4xx",
    "request_429",
    "request_5xx",
    "request_unclassified",
    "spillover_requests",
)

TOKEN_SUMMARY_FIELDS = (
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "active_tokens",
    "cache_read_input_tokens",
    "cache_write_1h_input_tokens",
    "cache_write_5m_input_tokens",
    "cached_tokens",
    "audio_input_tokens",
    "audio_output_tokens",
)

SUMMARY_VALUE_FIELDS = REQUEST_SUMMARY_FIELDS + TOKEN_SUMMARY_FIELDS

OPERATIONAL_SUMMARY_FIELDS = (
    "availability_metrics",
    "cache_match_rate_metrics",
    "latency_metrics",
    "throughput_metrics",
    "utilization_metrics",
)


def _token_summary_field(metric_name: str) -> str | None:
    name = re.sub(r"[^a-z0-9]", "", metric_name.lower())
    if "audio" in name and any(word in name for word in ("prompt", "input")):
        return "audio_input_tokens"
    if "audio" in name and any(word in name for word in ("completion", "output")):
        return "audio_output_tokens"
    if name == "activetokens" or name.endswith("activetokens"):
        return "active_tokens"
    if "ephemeral1h" in name or "cachewrite1h" in name:
        return "cache_write_1h_input_tokens"
    if "ephemeral5m" in name or "cachewrite5m" in name:
        return "cache_write_5m_input_tokens"
    if "cacheread" in name:
        return "cache_read_input_tokens"
    if "cached" in name or "cachewrite" in name:
        return "cached_tokens"
    if name in {"processedprompttokens", "inputtokens", "azureopenaiinputtokens"}:
        return "input_tokens"
    if name in {"generatedtokens", "outputtokens", "azureopenaioutputtokens"}:
        return "output_tokens"
    if name in {"tokentransaction", "totaltokens", "azureopenaitotaltokens"}:
        return "total_tokens"
    return None


def _operational_summary_field(metric_name: str, category: str = "") -> str:
    combined = re.sub(r"[^a-z0-9]", "", f"{metric_name}{category}".lower())
    if "availability" in combined:
        return "availability_metrics"
    if "cachematchrate" in combined:
        return "cache_match_rate_metrics"
    if "tokenpersecond" in combined or "tokenspersecond" in combined or "throughput" in combined:
        return "throughput_metrics"
    if "utilization" in combined or "capacity" in combined:
        return "utilization_metrics"
    return "latency_metrics"


def _add_metric_statistics(
    statistics: dict[str, dict[str, dict[str, Any]]],
    field_name: str,
    row: dict[str, Any],
) -> None:
    metric_name = str(row.get("metric_name") or "unknown")
    metric = statistics.setdefault(field_name, {}).setdefault(
        metric_name,
        {
            "unit": str(row.get("unit") or "Unspecified"),
            "minimum": None,
            "maximum": None,
            "weighted_sum": 0.0,
            "weight": 0.0,
            "averages": [],
            "points": 0,
        },
    )
    metric["points"] += 1
    minimum = row.get("minimum")
    maximum = row.get("maximum")
    average = row.get("average")
    count = row.get("count")
    if isinstance(minimum, (int, float)):
        metric["minimum"] = (
            float(minimum)
            if metric["minimum"] is None
            else min(metric["minimum"], float(minimum))
        )
    if isinstance(maximum, (int, float)):
        metric["maximum"] = (
            float(maximum)
            if metric["maximum"] is None
            else max(metric["maximum"], float(maximum))
        )
    if isinstance(average, (int, float)):
        metric["averages"].append(float(average))
        if isinstance(count, (int, float)) and float(count) > 0:
            metric["weighted_sum"] += float(average) * float(count)
            metric["weight"] += float(count)


def _format_number(value: float | int) -> str:
    numeric = float(value)
    return str(int(numeric)) if numeric.is_integer() else f"{numeric:.6g}"


def _format_metric_statistics(metrics: dict[str, dict[str, Any]]) -> str:
    formatted: list[str] = []
    for metric_name, metric in sorted(metrics.items()):
        details = [f"unit={metric['unit']}"]
        if metric["weight"]:
            details.append(
                "weighted_avg="
                + _format_number(metric["weighted_sum"] / metric["weight"])
            )
        elif len(metric["averages"]) == 1:
            details.append("avg=" + _format_number(metric["averages"][0]))
        elif metric["averages"]:
            details.append(f"unaggregated_avg_points={len(metric['averages'])}")
        if metric["minimum"] is not None:
            details.append("min=" + _format_number(metric["minimum"]))
        if metric["maximum"] is not None:
            details.append("max=" + _format_number(metric["maximum"]))
        details.append(f"points={metric['points']}")
        formatted.append(f"{metric_name}[{';'.join(details)}]")
    return "|".join(formatted)


def _summary_rows(
    rows: list[dict[str, Any]],
    config: AuditConfig | None = None,
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for row in rows:
        group = row.get("group")
        if group not in {"requests", "token_usage", "latency_capacity"}:
            continue
        token_field = (
            _token_summary_field(str(row.get("metric_name") or ""))
            if group == "token_usage"
            else None
        )
        key = (
            str(row.get("family") or "other"),
            str(row.get("ModelDeploymentName") or ""),
            str(row.get("ModelName") or ""),
            str(row.get("ModelVersion") or ""),
            str(row.get("Region") or ""),
        )
        summary = grouped.setdefault(
            key,
            {
                "family": key[0],
                "deployment": key[1],
                "model": key[2],
                "version": key[3],
                "region": key[4],
                **{field: 0.0 for field in SUMMARY_VALUE_FIELDS},
                "_request_seen": False,
                "_token_fields_seen": set(),
                "_tier_transitions": {},
                "_operational_statistics": {},
                "_provider_usage": {},
                "_source_metrics": set(),
                "_groups_seen": set(),
            },
        )
        summary["_groups_seen"].add(group)
        metric_name = str(row.get("metric_name") or "unknown")
        if group == "latency_capacity":
            operational_field = _operational_summary_field(
                metric_name, str(row.get("category") or "")
            )
            _add_metric_statistics(
                summary["_operational_statistics"], operational_field, row
            )
            summary["_source_metrics"].add(metric_name)
            continue
        value = row.get("total")
        if not isinstance(value, (int, float)):
            continue
        numeric = float(value)
        summary["_source_metrics"].add(metric_name)
        if group == "requests":
            summary["_request_seen"] = True
            summary["request_total"] += numeric
            if str(row.get("IsSpillover") or "").lower() in {"true", "1", "yes"}:
                summary["spillover_requests"] += numeric
            requested_tier = str(row.get("ServiceTierRequest") or "")
            returned_tier = str(row.get("ServiceTierResponse") or "")
            if requested_tier and returned_tier and requested_tier != returned_tier:
                transition = f"{requested_tier}->{returned_tier}"
                summary["_tier_transitions"][transition] = (
                    summary["_tier_transitions"].get(transition, 0.0) + numeric
                )
            status = str(row.get("StatusCode") or "").strip().lower()
            if re.fullmatch(r"2\d\d", status) or status in {"success", "successful", "successfulcalls"}:
                summary["request_success"] += numeric
            elif status == "429":
                summary["request_429"] += numeric
            elif re.fullmatch(r"4\d\d", status) or status in {"clienterror", "clienterrors"}:
                summary["request_4xx"] += numeric
            elif re.fullmatch(r"5\d\d", status) or status in {"servererror", "servererrors"}:
                summary["request_5xx"] += numeric
            else:
                summary["request_unclassified"] += numeric
        else:
            if token_field:
                summary[token_field] += numeric
                summary["_token_fields_seen"].add(token_field)
            else:
                summary["_provider_usage"][metric_name] = (
                    summary["_provider_usage"].get(metric_name, 0.0) + numeric
                )

    output: list[dict[str, Any]] = []
    for key in sorted(grouped):
        summary = grouped[key]
        if not summary.pop("_request_seen"):
            for field in REQUEST_SUMMARY_FIELDS:
                summary[field] = None
        token_fields_seen = summary.pop("_token_fields_seen")
        for field in TOKEN_SUMMARY_FIELDS:
            if field not in token_fields_seen:
                summary[field] = None
        transitions = summary.pop("_tier_transitions")
        summary["service_tier_transitions"] = "|".join(
            f"{name}:{_format_number(value)}"
            for name, value in sorted(transitions.items())
        )
        operational_statistics = summary.pop("_operational_statistics")
        for field in OPERATIONAL_SUMMARY_FIELDS:
            summary[field] = _format_metric_statistics(
                operational_statistics.get(field, {})
            )
        provider_usage = summary.pop("_provider_usage")
        summary["provider_specific_usage_metrics"] = "|".join(
            f"{name}={_format_number(value)}"
            for name, value in sorted(provider_usage.items())
        )
        summary["start_time_utc"] = config.start_time_utc if config else ""
        summary["end_time_utc"] = config.end_time_utc if config else ""
        groups_seen = summary.pop("_groups_seen")
        summary["requested_interval"] = (
            "PT1M"
            if groups_seen.intersection({"requests", "token_usage"})
            else (config.interval if config else "")
        )
        summary["source_metrics"] = ",".join(sorted(summary.pop("_source_metrics")))
        for field in SUMMARY_VALUE_FIELDS:
            if isinstance(summary[field], float) and summary[field].is_integer():
                summary[field] = int(summary[field])
        output.append(summary)
    return output


MINUTE_USAGE_FIELDS = [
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


def _minute_usage_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("group") not in {"requests", "token_usage"}:
            continue
        timestamp = str(row.get("time_utc") or "")
        if not timestamp:
            continue
        try:
            minute = _parse_utc(timestamp, "time_utc").replace(second=0, microsecond=0)
        except ConfigError:
            continue
        grouped.setdefault(_iso_utc(minute), []).append(row)

    output: list[dict[str, Any]] = []
    for minute_utc in sorted(grouped):
        for summary in _summary_rows(grouped[minute_utc]):
            output.append(
                {
                    "minute_utc": minute_utc,
                    "family": summary["family"],
                    "deployment": summary["deployment"],
                    "model": summary["model"],
                    "version": summary["version"],
                    "region": summary["region"],
                    "rpm": summary["request_total"],
                    "successful_requests": summary["request_success"],
                    "request_429": summary["request_429"],
                    "request_4xx": summary["request_4xx"],
                    "request_5xx": summary["request_5xx"],
                    "unclassified_requests": summary["request_unclassified"],
                    "input_tpm": summary["input_tokens"],
                    "output_tpm": summary["output_tokens"],
                    "total_tpm": summary["total_tokens"],
                    "active_tpm": summary["active_tokens"],
                    "cache_read_input_tpm": summary["cache_read_input_tokens"],
                    "cache_write_input_tpm": summary["cached_tokens"],
                    "cache_write_5m_input_tpm": summary[
                        "cache_write_5m_input_tokens"
                    ],
                    "cache_write_1h_input_tpm": summary[
                        "cache_write_1h_input_tokens"
                    ],
                    "audio_input_tpm": summary["audio_input_tokens"],
                    "audio_output_tpm": summary["audio_output_tokens"],
                    "source_metrics": summary["source_metrics"],
                }
            )
    return output


def write_report(result: CollectionResult, output_dir: str | Path) -> Path:
    report_dir = Path(output_dir)
    if report_dir.exists() and any(report_dir.iterdir()):
        raise ConfigError(
            f"Output directory is not empty: {report_dir}. Choose a new directory to avoid mixing runs."
        )
    raw_metrics_dir = report_dir / "raw" / "metrics"
    raw_metrics_dir.mkdir(parents=True, exist_ok=True)

    safe_definitions = sanitize_for_output(result.definitions_payload)
    (report_dir / "raw" / "metric_definitions.json").write_text(
        json.dumps(safe_definitions, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    for metric_name, payload in result.raw_metrics.items():
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", metric_name)
        (raw_metrics_dir / f"{safe_name}.json").write_text(
            json.dumps(sanitize_for_output(payload), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    _write_csv(report_dir / "all_metrics.csv", result.rows, BASE_ROW_FIELDS)
    _write_csv(
        report_dir / "requests_by_status.csv",
        [row for row in result.rows if row.get("group") == "requests"],
        BASE_ROW_FIELDS,
    )
    _write_csv(
        report_dir / "token_usage.csv",
        [row for row in result.rows if row.get("group") == "token_usage"],
        BASE_ROW_FIELDS,
    )
    _write_csv(
        report_dir / "latency_capacity.csv",
        [row for row in result.rows if row.get("group") == "latency_capacity"],
        BASE_ROW_FIELDS,
    )
    _write_csv(
        report_dir / "content_safety.csv",
        [row for row in result.rows if row.get("group") == "content_safety"],
        BASE_ROW_FIELDS,
    )
    _write_csv(
        report_dir / "usage_by_minute.csv",
        _minute_usage_rows(result.rows),
        MINUTE_USAGE_FIELDS,
    )
    _write_csv(
        report_dir / "summary.csv",
        _summary_rows(result.rows, result.config),
        [
            "start_time_utc",
            "end_time_utc",
            "requested_interval",
            "family",
            "deployment",
            "model",
            "version",
            "region",
            *SUMMARY_VALUE_FIELDS,
            "service_tier_transitions",
            "provider_specific_usage_metrics",
            *OPERATIONAL_SUMMARY_FIELDS,
            "source_metrics",
        ],
    )
    _write_csv(
        report_dir / "metric_inventory.csv",
        result.inventory,
        [
            "metric_name",
            "display_name",
            "category",
            "family",
            "group",
            "unit",
            "primary_aggregation",
            "supported_aggregations",
            "dimensions",
            "time_grains",
            "included",
            "reason",
            "query_status",
            "row_count",
            "requested_interval",
            "returned_interval",
            "requested_timespan",
            "returned_timespan",
            "chunk_count",
            "series_count",
            "series_cap_reached",
            "retry_count",
            "error",
        ],
    )
    (report_dir / "diagnostics.txt").write_text(
        "\n".join(f"- {message}" for message in result.diagnostics) + "\n",
        encoding="utf-8",
    )
    run_info = sanitize_for_output(
        {
            "account_name": result.config.account_name,
            "resource_id": result.config.resource_id,
            "start_time_utc": result.config.start_time_utc,
            "end_time_utc": result.config.end_time_utc,
            "requested_interval": result.config.interval,
            "requested_intervals": sorted(
                {
                    str(item.get("requested_interval"))
                    for item in result.inventory
                    if item.get("requested_interval")
                }
            ),
            "usage_interval": "PT1M",
            "auxiliary_interval": result.config.interval,
            "total_metric_chunks": sum(
                int(item.get("chunk_count") or 0) for item in result.inventory
            ),
            "interval_adjustments": [
                {
                    "metric_name": str(item.get("metric_name")),
                    "returned_interval": str(item.get("returned_interval")),
                }
                for item in result.inventory
                if item.get("returned_interval")
                and item.get("returned_interval") != item.get("requested_interval")
            ],
            "series_cap_reached_metrics": sorted(
                str(item.get("metric_name"))
                for item in result.inventory
                if item.get("series_cap_reached")
            ),
            "max_series": result.config.max_series,
            "deployment_filter": result.config.deployment_filter,
            "authentication_mode": result.config.auth_mode,
            "generated_time_utc": _iso_utc(datetime.now(timezone.utc)),
            "metric_definitions": len(result.inventory),
            "metrics_selected": sum(bool(item.get("included")) for item in result.inventory),
            "metrics_with_errors": sum(item.get("query_status") == "error" for item in result.inventory),
            "metric_datapoints": len(result.rows),
            "automatic_retries": sum(
                int(item.get("retry_count") or 0) for item in result.inventory
            ),
            "request_metric_families": sorted(
                {
                    str(row.get("family"))
                    for row in result.rows
                    if row.get("group") == "requests"
                }
            ),
            "billing_boundary": "Operational platform metrics are not Azure invoice line items.",
        }
    )
    (report_dir / "run_info.json").write_text(
        json.dumps(run_info, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report_dir


def _default_output_dir(config: AuditConfig) -> Path:
    if config.output_dir:
        return Path(config.output_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path.cwd() / f"report-{stamp}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect Foundry/Azure OpenAI diagnostic metrics through ARM REST APIs."
    )
    parser.add_argument("--config", required=True, help="Path to the JSON configuration file")
    parser.add_argument("--output", help="Override the report output directory")
    parser.add_argument(
        "--validate-config",
        action="store_true",
        help="Validate configuration without authenticating or calling Azure",
    )
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.validate_config:
            print(f"Configuration valid for account: {config.account_name}")
            return 0
        credential = build_credential(config)
        client = ArmMetricsClient(credential)
        result = collect_metrics(config, client)
        report_dir = write_report(result, args.output or _default_output_dir(config))
        print(f"Report written to: {report_dir.resolve()}")
        return 0
    except ConfigError as exc:
        print(f"Configuration error: {sanitize_for_output(str(exc))}", file=sys.stderr)
        return 2
    except ArmApiError as exc:
        print(
            f"Azure Monitor request failed: HTTP {exc.status_code}. Check resource access and the configured UTC window.",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # Keep the customer entry point concise and secret-safe.
        print(f"Audit failed: {sanitize_for_output(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
