#!/usr/bin/env python3
"""Friendly orchestration for Azure Foundry usage collection."""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
import urllib.error
import urllib.parse
import urllib.request

import azure_foundry_metrics_audit as metrics
import excel_report


class AppError(RuntimeError):
    """Customer-actionable application error."""


@dataclass(frozen=True)
class SubscriptionChoice:
    subscription_id: str
    name: str
    is_default: bool = False

    @property
    def display_label(self) -> str:
        suffix = self.subscription_id[-4:] if self.subscription_id else "????"
        default = " [default]" if self.is_default else ""
        return f"{self.name} (…{suffix}){default}"


@dataclass(frozen=True)
class AccountChoice:
    resource_id: str
    name: str
    resource_group: str
    kind: str
    location: str

    @property
    def display_label(self) -> str:
        return f"{self.name} | {self.kind or 'unknown kind'} | {self.location} | {self.resource_group}"


def validate_time_hours(value: Any) -> int:
    if isinstance(value, bool):
        raise AppError("--time must be a positive whole number of hours")
    try:
        hours = int(value)
    except (TypeError, ValueError) as exc:
        raise AppError("--time must be a positive whole number of hours") from exc
    if isinstance(value, float) and not value.is_integer():
        raise AppError("--time must be a positive whole number of hours")
    if hours <= 0:
        raise AppError("--time must be a positive whole number of hours")
    return hours


def _parse_exact_utc(value: str, flag_name: str) -> datetime:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError) as exc:
        raise AppError(
            f"{flag_name} must use UTC format YYYY-MM-DDTHH:MM:SSZ"
        ) from exc
    return parsed.replace(tzinfo=timezone.utc)


def resolve_time_window(
    time_hours: Any | None,
    start: str | None,
    end: str | None,
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    if time_hours is not None and (start is not None or end is not None):
        raise AppError("--time cannot be combined with --start/--end")
    if (start is None) != (end is None):
        raise AppError("--start and --end must be provided together")
    if start is not None and end is not None:
        start_time = _parse_exact_utc(start, "--start")
        end_time = _parse_exact_utc(end, "--end")
    else:
        hours = validate_time_hours(720 if time_hours is None else time_hours)
        end_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
            microsecond=0
        )
        start_time = end_time - timedelta(hours=hours)
    if start_time >= end_time:
        raise AppError("--start must be earlier than --end")
    return start_time, end_time


def make_audit_config(
    resource_id: str,
    lookback_hours: Any | None = None,
    *,
    start: str | None = None,
    end: str | None = None,
    now: datetime | None = None,
) -> metrics.AuditConfig:
    start_time, end_time = resolve_time_window(
        lookback_hours, start, end, now=now
    )
    match = re.fullmatch(
        r"/subscriptions/[^/]+/resourceGroups/[^/]+/providers/"
        r"Microsoft\.CognitiveServices/accounts/([^/]+)",
        resource_id.rstrip("/"),
        flags=re.IGNORECASE,
    )
    if not match:
        raise AppError("Selected resource is not a valid Cognitive Services account resource ID")
    return metrics.AuditConfig(
        resource_id=resource_id.rstrip("/"),
        account_name=match.group(1),
        start_time_utc=metrics._iso_utc(start_time),
        end_time_utc=metrics._iso_utc(end_time),
        interval="PT1H",
        auth_mode="azure-cli",
    )


def ensure_azure_login(
    run_command: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    common = {"text": True, "capture_output": True, "check": False}
    cached = run_command(["az", "account", "show", "--output", "none"], **common)
    if cached.returncode == 0:
        return False
    login = run_command(
        ["az", "login", "--use-device-code", "--output", "none"],
        text=True,
        check=False,
    )
    if login.returncode != 0:
        raise AppError("Azure device-code login did not complete")
    return True


def parse_subscriptions(payload: Any) -> list[SubscriptionChoice]:
    if not isinstance(payload, list):
        raise AppError("Azure CLI returned an unexpected subscription list")
    choices = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("id") or not item.get("name"):
            continue
        if str(item.get("state") or "Enabled").lower() != "enabled":
            continue
        choices.append(
            SubscriptionChoice(
                subscription_id=str(item["id"]),
                name=str(item["name"]),
                is_default=bool(item.get("isDefault", False)),
            )
        )
    return sorted(choices, key=lambda item: (not item.is_default, item.name.lower()))


def parse_accounts(payload: Any) -> list[AccountChoice]:
    if not isinstance(payload, list):
        raise AppError("Azure CLI returned an unexpected account list")
    choices = []
    pattern = re.compile(
        r"/subscriptions/[^/]+/resourceGroups/[^/]+/providers/"
        r"Microsoft\.CognitiveServices/accounts/[^/]+$",
        flags=re.IGNORECASE,
    )
    for item in payload:
        if not isinstance(item, dict):
            continue
        resource_id = str(item.get("id") or "").rstrip("/")
        if not pattern.fullmatch(resource_id):
            continue
        choices.append(
            AccountChoice(
                resource_id=resource_id,
                name=str(item.get("name") or resource_id.rsplit("/", 1)[-1]),
                resource_group=str(item.get("resourceGroup") or ""),
                kind=str(item.get("kind") or ""),
                location=str(item.get("location") or ""),
            )
        )
    return sorted(choices, key=lambda item: (item.name.lower(), item.resource_group.lower()))


def select_numbered(
    items: Sequence[Any],
    *,
    title: str,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> Any:
    if not items:
        raise AppError(f"No choices available for: {title}")
    if len(items) == 1:
        print_fn(f"{title}: {items[0].display_label}")
        return items[0]
    print_fn(title + ":")
    for index, item in enumerate(items, start=1):
        print_fn(f"  {index}. {item.display_label}")
    while True:
        answer = input_fn(f"Enter 1-{len(items)}: ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(items):
            return items[int(answer) - 1]
        print_fn("Invalid selection.")


def _run_az_json(
    arguments: list[str],
    run_command: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Any:
    result = run_command(
        ["az", *arguments, "--output", "json"],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "Azure CLI command failed").strip()
        raise AppError(metrics.sanitize_for_output(message))
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise AppError("Azure CLI returned invalid JSON") from exc


def list_subscriptions(
    run_command: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[SubscriptionChoice]:
    return parse_subscriptions(_run_az_json(["account", "list", "--all"], run_command))


def list_accounts(
    subscription_id: str,
    run_command: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[AccountChoice]:
    payload = _run_az_json(
        [
            "resource",
            "list",
            "--subscription",
            subscription_id,
            "--resource-type",
            "Microsoft.CognitiveServices/accounts",
        ],
        run_command,
    )
    return parse_accounts(payload)


def validate_new_api_url(value: str) -> str:
    url = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if not parsed.hostname or parsed.scheme not in {"http", "https"}:
        raise AppError("New API URL must be a complete HTTP(S) URL")
    is_local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not is_local:
        raise AppError("New API URL must use HTTPS except for localhost")
    return url


def _new_api_transport(
    url: str,
    headers: dict[str, str],
    params: dict[str, str],
) -> dict[str, Any]:
    request = urllib.request.Request(
        url + "?" + urllib.parse.urlencode(params),
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise AppError(f"New API log request failed with HTTP {exc.code}") from exc
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise AppError(f"New API log request failed: {exc}") from exc


def fetch_new_api_logs(
    base_url: str,
    access_token: str,
    start_timestamp: int,
    end_timestamp: int,
    *,
    user_id: str | None = None,
    transport: Callable[[str, dict[str, str], dict[str, str]], dict[str, Any]] = _new_api_transport,
    page_size: int = 100,
) -> list[dict[str, Any]]:
    url = validate_new_api_url(base_url) + "/api/log/"
    if not access_token:
        raise AppError("New API administrator access token is required")
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
        "User-Agent": "foundry-usage/1.0",
    }
    if user_id:
        headers["New-Api-User"] = str(user_id)
    logs: list[dict[str, Any]] = []
    # Type 5 is Error in current source. Type 4 is also queried because older
    # published API documentation described it as Error; status_code content
    # lets normalization retain compatible error evidence without guessing.
    for log_type in (2, 4, 5):
        page = 1
        retrieved_for_type = 0
        while True:
            params = {
                "p": str(page),
                "page_size": str(page_size),
                "type": str(log_type),
                "start_timestamp": str(start_timestamp),
                "end_timestamp": str(end_timestamp),
            }
            payload = transport(url, headers, params)
            if not isinstance(payload, dict) or payload.get("success") is not True:
                raise AppError("New API rejected the log query")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise AppError("New API returned an unexpected log response")
            items = data.get("items") or []
            if not isinstance(items, list):
                raise AppError("New API returned invalid log items")
            logs.extend(item for item in items if isinstance(item, dict))
            retrieved_for_type += len(items)
            try:
                total = int(data.get("total") or 0)
            except (TypeError, ValueError) as exc:
                raise AppError("New API returned an invalid total") from exc
            if total < 0:
                raise AppError("New API returned an invalid total")
            if not items or retrieved_for_type >= total or len(items) < page_size:
                break
            page += 1
            if page > 10000:
                raise AppError("New API log pagination exceeded 10000 pages")
    return logs


def _number(value: Any, default: int | float = 0) -> int | float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return int(parsed) if parsed.is_integer() else parsed


def _utc_minute(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    return metrics._iso_utc(
        parsed.astimezone(timezone.utc).replace(second=0, microsecond=0)
    )


def _new_api_http_status_code(content: Any, other: dict[str, Any]) -> int | str:
    for key in ("status_code", "upstream_status"):
        candidate = _number(other.get(key), default=0)
        if isinstance(candidate, (int, float)) and 100 <= candidate <= 599:
            return int(candidate)
    match = re.search(
        r"\bstatus[_ ]code\s*[:=]\s*([1-5][0-9]{2})\b",
        str(content or ""),
        flags=re.IGNORECASE,
    )
    return int(match.group(1)) if match else ""


def normalize_new_api_log(item: dict[str, Any]) -> dict[str, Any]:
    try:
        created_at = int(item.get("created_at") or 0)
        created = datetime.fromtimestamp(created_at, tz=timezone.utc)
    except (TypeError, ValueError, OSError) as exc:
        raise AppError("New API log contains an invalid created_at value") from exc
    other_value = item.get("other")
    if isinstance(other_value, str):
        try:
            other = json.loads(other_value) if other_value else {}
        except json.JSONDecodeError:
            other = {}
    elif isinstance(other_value, dict):
        other = other_value
    else:
        other = {}
    if not isinstance(other, dict):
        other = {}

    input_tokens = _number(item.get("prompt_tokens"))
    output_tokens = _number(item.get("completion_tokens"))
    log_type_number = int(_number(item.get("type")))
    created_utc = metrics._iso_utc(created)
    http_status_code = _new_api_http_status_code(item.get("content"), other)
    if log_type_number == 2:
        log_type = "consume"
    elif log_type_number == 5 or (log_type_number == 4 and http_status_code != ""):
        log_type = "error"
    elif log_type_number == 4:
        log_type = "system"
    else:
        log_type = str(log_type_number)
    return {
        "created_at_utc": created_utc,
        "bucket_start_utc": _utc_minute(created_utc),
        "log_type": log_type,
        "log_type_code": log_type_number,
        "http_status_code": http_status_code,
        "request_count": 1,
        "model_name": str(item.get("model_name") or ""),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "cache_read_input_tokens": _number(other.get("cache_tokens")),
        "cache_write_input_tokens": _number(other.get("cache_creation_tokens")),
        "cache_write_5m_input_tokens": _number(other.get("cache_creation_tokens_5m")),
        "cache_write_1h_input_tokens": _number(other.get("cache_creation_tokens_1h")),
        "quota": _number(item.get("quota")),
        "use_time_seconds": _number(item.get("use_time")),
        "is_stream": bool(item.get("is_stream")),
        "channel_id": _number(item.get("channel", item.get("channel_id"))),
        "channel_name": str(item.get("channel_name") or ""),
        "group": str(item.get("group") or ""),
        "request_id": str(item.get("request_id") or ""),
        "upstream_request_id": str(item.get("upstream_request_id") or ""),
        "request_path": str(other.get("request_path") or ""),
        "first_response_time_ms": _number(other.get("frt")),
        "billing_source": str(other.get("billing_source") or ""),
        "model_ratio": _number(other.get("model_ratio")),
        "group_ratio": _number(other.get("group_ratio")),
        "completion_ratio": _number(other.get("completion_ratio")),
        "cache_ratio": _number(other.get("cache_ratio")),
        "cache_creation_ratio": _number(other.get("cache_creation_ratio")),
    }


def _comparison_model_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _blank_new_aggregate(bucket: str, model_name: str) -> dict[str, Any]:
    return {
        "bucket_start_utc": bucket,
        "model_name": model_name,
        "new_api_requests": 0.0,
        "new_api_errors": 0.0,
        "new_api_input_tokens": 0.0,
        "new_api_output_tokens": 0.0,
        "new_api_total_tokens": 0.0,
        "new_api_cache_read_input_tokens": 0.0,
        "new_api_cache_write_input_tokens": 0.0,
        "new_api_cache_write_5m_input_tokens": 0.0,
        "new_api_cache_write_1h_input_tokens": 0.0,
        "new_api_quota": 0.0,
    }


def _aggregate_new_api(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if row.get("log_type") not in {"consume", "error"}:
            continue
        bucket = str(row.get("bucket_start_utc") or "")
        model_name = str(row.get("model_name") or "")
        key = (bucket, _comparison_model_key(model_name))
        item = grouped.setdefault(key, _blank_new_aggregate(bucket, model_name))
        item["new_api_requests"] += float(_number(row.get("request_count")))
        if row.get("log_type") == "error":
            item["new_api_errors"] += float(_number(row.get("request_count")))
        item["new_api_input_tokens"] += float(_number(row.get("input_tokens")))
        item["new_api_output_tokens"] += float(_number(row.get("output_tokens")))
        item["new_api_total_tokens"] += float(_number(row.get("total_tokens")))
        item["new_api_cache_read_input_tokens"] += float(
            _number(row.get("cache_read_input_tokens"))
        )
        item["new_api_cache_write_input_tokens"] += float(
            _number(row.get("cache_write_input_tokens"))
        )
        item["new_api_cache_write_5m_input_tokens"] += float(
            _number(row.get("cache_write_5m_input_tokens"))
        )
        item["new_api_cache_write_1h_input_tokens"] += float(
            _number(row.get("cache_write_1h_input_tokens"))
        )
        item["new_api_quota"] += float(_number(row.get("quota")))
    return grouped


def _blank_azure_aggregate(
    bucket: str, family: str, deployment: str, model_name: str
) -> dict[str, Any]:
    return {
        "bucket_start_utc": bucket,
        "azure_family": family,
        "azure_deployment": deployment,
        "azure_model_name": model_name,
        "azure_requests": 0.0,
        "azure_input_tokens": 0.0,
        "azure_output_tokens": 0.0,
        "azure_total_tokens": 0.0,
        "azure_cache_read_input_tokens": 0.0,
        "azure_cached_tokens": 0.0,
        "azure_cache_write_5m_input_tokens": 0.0,
        "azure_cache_write_1h_input_tokens": 0.0,
    }


def _aggregate_azure(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    token_targets = {
        "input_tokens": "azure_input_tokens",
        "output_tokens": "azure_output_tokens",
        "total_tokens": "azure_total_tokens",
        "cache_read_input_tokens": "azure_cache_read_input_tokens",
        "cached_tokens": "azure_cached_tokens",
        "cache_write_5m_input_tokens": "azure_cache_write_5m_input_tokens",
        "cache_write_1h_input_tokens": "azure_cache_write_1h_input_tokens",
    }
    for row in rows:
        if row.get("group") not in {"requests", "token_usage"}:
            continue
        value = row.get("total")
        if not isinstance(value, (int, float)):
            continue
        bucket = _utc_minute(str(row.get("time_utc") or ""))
        family = str(row.get("family") or "other")
        deployment = str(row.get("ModelDeploymentName") or "")
        model_name = str(row.get("ModelName") or "")
        key = (bucket, family, deployment, model_name)
        item = grouped.setdefault(
            key, _blank_azure_aggregate(bucket, family, deployment, model_name)
        )
        if row.get("group") == "requests":
            item["azure_requests"] += float(value)
        else:
            target = token_targets.get(metrics._token_summary_field(str(row.get("metric_name") or "")))
            if target:
                item[target] += float(value)
    return grouped


def _clean_counts(row: dict[str, Any]) -> dict[str, Any]:
    for key, value in list(row.items()):
        if isinstance(value, float) and value.is_integer():
            row[key] = int(value)
    return row


def build_new_api_azure_comparison(
    new_api_rows: list[dict[str, Any]],
    azure_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    new_groups = _aggregate_new_api(new_api_rows)
    azure_groups = _aggregate_azure(azure_rows)
    output: list[dict[str, Any]] = []
    matched_new: set[tuple[str, str]] = set()
    model_fallback_counts: dict[tuple[str, str, str], int] = {}
    for azure in azure_groups.values():
        model_key = _comparison_model_key(azure["azure_model_name"])
        if model_key:
            fallback_key = (
                azure["bucket_start_utc"],
                azure["azure_family"],
                model_key,
            )
            model_fallback_counts[fallback_key] = model_fallback_counts.get(fallback_key, 0) + 1

    for key in sorted(azure_groups):
        azure = azure_groups[key]
        deployment_key = _comparison_model_key(azure["azure_deployment"])
        model_key = _comparison_model_key(azure["azure_model_name"])
        deployment_candidate = (azure["bucket_start_utc"], deployment_key)
        model_candidate = (azure["bucket_start_utc"], model_key)
        ambiguous_model = False
        if deployment_key and deployment_candidate in new_groups:
            candidate_key = deployment_candidate
            match_basis = "deployment"
        elif model_key and model_candidate in new_groups:
            candidate_key = model_candidate
            fallback_key = (
                azure["bucket_start_utc"],
                azure["azure_family"],
                model_key,
            )
            ambiguous_model = model_fallback_counts.get(fallback_key, 0) > 1
            match_basis = "model" if not ambiguous_model else ""
        else:
            candidate_key = deployment_candidate if deployment_key else model_candidate
            match_basis = ""
        new = None if ambiguous_model else new_groups.get(candidate_key)
        if new:
            matched_new.add(candidate_key)
        row = {
            **azure,
            "new_api_model_name": new["model_name"] if new else "",
            "match_status": (
                "matched"
                if new
                else ("ambiguous_model_match" if ambiguous_model else "azure_unmatched")
            ),
            "match_basis": match_basis,
            **(
                {key: value for key, value in new.items() if key not in {"bucket_start_utc", "model_name"}}
                if new
                else {
                    key: None
                    for key in _blank_new_aggregate("", "")
                    if key not in {"bucket_start_utc", "model_name"}
                }
            ),
        }
        if new:
            row["request_difference_new_minus_azure"] = new["new_api_requests"] - azure["azure_requests"]
            row["input_token_difference_new_minus_azure"] = new["new_api_input_tokens"] - azure["azure_input_tokens"]
            row["output_token_difference_new_minus_azure"] = new["new_api_output_tokens"] - azure["azure_output_tokens"]
            row["total_token_difference_new_minus_azure"] = new["new_api_total_tokens"] - azure["azure_total_tokens"]
            row["cache_read_token_difference_new_minus_azure"] = (
                new["new_api_cache_read_input_tokens"]
                - azure["azure_cache_read_input_tokens"]
            )
            row["cache_write_token_difference_new_minus_azure"] = (
                new["new_api_cache_write_input_tokens"] - azure["azure_cached_tokens"]
            )
            row["cache_write_5m_token_difference_new_minus_azure"] = (
                new["new_api_cache_write_5m_input_tokens"]
                - azure["azure_cache_write_5m_input_tokens"]
            )
            row["cache_write_1h_token_difference_new_minus_azure"] = (
                new["new_api_cache_write_1h_input_tokens"]
                - azure["azure_cache_write_1h_input_tokens"]
            )
        else:
            row["request_difference_new_minus_azure"] = None
            row["input_token_difference_new_minus_azure"] = None
            row["output_token_difference_new_minus_azure"] = None
            row["total_token_difference_new_minus_azure"] = None
            row["cache_read_token_difference_new_minus_azure"] = None
            row["cache_write_token_difference_new_minus_azure"] = None
            row["cache_write_5m_token_difference_new_minus_azure"] = None
            row["cache_write_1h_token_difference_new_minus_azure"] = None
        output.append(_clean_counts(row))

    for key in sorted(set(new_groups) - matched_new):
        new = new_groups[key]
        row = {
            "bucket_start_utc": new["bucket_start_utc"],
            "azure_family": "",
            "azure_deployment": "",
            "azure_model_name": "",
            "azure_requests": None,
            "azure_input_tokens": None,
            "azure_output_tokens": None,
            "azure_total_tokens": None,
            "azure_cache_read_input_tokens": None,
            "azure_cached_tokens": None,
            "azure_cache_write_5m_input_tokens": None,
            "azure_cache_write_1h_input_tokens": None,
            "new_api_model_name": new["model_name"],
            "match_status": "new_api_unmatched",
            "match_basis": "",
            **{key: value for key, value in new.items() if key not in {"bucket_start_utc", "model_name"}},
            "request_difference_new_minus_azure": None,
            "input_token_difference_new_minus_azure": None,
            "output_token_difference_new_minus_azure": None,
            "total_token_difference_new_minus_azure": None,
            "cache_read_token_difference_new_minus_azure": None,
            "cache_write_token_difference_new_minus_azure": None,
            "cache_write_5m_token_difference_new_minus_azure": None,
            "cache_write_1h_token_difference_new_minus_azure": None,
        }
        output.append(_clean_counts(row))
    return output


NEW_API_LOG_FIELDS = [
    "created_at_utc",
    "bucket_start_utc",
    "log_type",
    "log_type_code",
    "http_status_code",
    "request_count",
    "model_name",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cache_read_input_tokens",
    "cache_write_input_tokens",
    "cache_write_5m_input_tokens",
    "cache_write_1h_input_tokens",
    "quota",
    "use_time_seconds",
    "is_stream",
    "channel_id",
    "channel_name",
    "group",
    "request_id",
    "upstream_request_id",
    "request_path",
    "first_response_time_ms",
    "billing_source",
    "model_ratio",
    "group_ratio",
    "completion_ratio",
    "cache_ratio",
    "cache_creation_ratio",
]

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

NEW_API_FIELD_MAPPING = [
    ("created_at", "created_at_utc", "bucket_start_utc", "Unix time converted to UTC"),
    ("type", "log_type/log_type_code", "new_api_errors", "Current source uses 2=consume, 4=system, 5=error; type 4 with status_code is retained as a legacy error"),
    ("content: status_code=...", "http_status_code", "", "Only the numeric HTTP status is extracted; the full content is not saved"),
    ("model_name", "model_name", "new_api_model_name", "Matched to Azure deployment first, model second"),
    ("prompt_tokens", "input_tokens", "new_api_input_tokens", "New API input token count"),
    ("completion_tokens", "output_tokens", "new_api_output_tokens", "New API output token count"),
    ("prompt_tokens + completion_tokens", "total_tokens", "new_api_total_tokens", "Calculated total"),
    ("other.cache_tokens", "cache_read_input_tokens", "new_api_cache_read_input_tokens", "Prompt-cache read tokens"),
    ("other.cache_creation_tokens", "cache_write_input_tokens", "new_api_cache_write_input_tokens", "Generic cache creation tokens"),
    ("other.cache_creation_tokens_5m", "cache_write_5m_input_tokens", "new_api_cache_write_5m_input_tokens", "Five-minute cache creation tokens"),
    ("other.cache_creation_tokens_1h", "cache_write_1h_input_tokens", "new_api_cache_write_1h_input_tokens", "One-hour cache creation tokens"),
    ("quota", "quota", "new_api_quota", "New API quota units; not Azure invoice currency"),
    ("use_time", "use_time_seconds", "", "Request duration"),
    ("other.frt", "first_response_time_ms", "", "First response time in milliseconds"),
    ("request_id", "request_id", "", "New API request correlation ID"),
    ("upstream_request_id", "upstream_request_id", "", "Upstream correlation ID when present"),
    ("other.model_ratio", "model_ratio", "", "Configured New API model ratio"),
    ("other.group_ratio", "group_ratio", "", "Configured New API group ratio"),
    ("other.completion_ratio", "completion_ratio", "", "Configured output ratio"),
    ("other.cache_ratio", "cache_ratio", "", "Configured cache-read ratio"),
]


def write_new_api_field_mapping(report_dir: str | Path) -> Path:
    path = Path(report_dir) / "new_api_field_mapping.csv"
    rows = [
        {
            "new_api_source_field": source,
            "report_field": report,
            "comparison_field": comparison,
            "notes": notes,
        }
        for source, report, comparison, notes in NEW_API_FIELD_MAPPING
    ]
    metrics._write_csv(
        path,
        rows,
        ["new_api_source_field", "report_field", "comparison_field", "notes"],
    )
    return path


def write_new_api_outputs(
    report_dir: str | Path,
    normalized_logs: list[dict[str, Any]],
    comparison_rows: list[dict[str, Any]],
) -> None:
    directory = Path(report_dir)
    metrics._write_csv(directory / "new_api_logs.csv", normalized_logs, NEW_API_LOG_FIELDS)
    metrics._write_csv(
        directory / "new_api_azure_comparison.csv",
        comparison_rows,
        COMPARISON_FIELDS,
    )
    write_new_api_field_mapping(directory)


REPORT_DESCRIPTIONS = {
    "foundry_usage_reconciliation.xlsx": "Customer-readable usage reconciliation workbook",
    "usage_by_minute.csv": "Minute TPM/RPM, status, and cache-usage view",
    "summary.csv": "Azure request and token reconciliation summary",
    "requests_by_status.csv": "Azure requests split by status and dimensions",
    "token_usage.csv": "Azure token metric time series",
    "latency_capacity.csv": "Azure latency, throughput, availability, and utilization",
    "diagnostics.txt": "Warnings, empty data, errors, overlap, and truncation findings",
    "metric_inventory.csv": "Available Azure metrics and query status",
    "new_api_logs.csv": "Privacy-reduced New API consumption and error logs",
    "new_api_azure_comparison.csv": "Minute New API versus Azure comparison",
    "new_api_field_mapping.csv": "New API source-to-report field mapping",
    "run_info.json": "Sanitized Azure run metadata",
    "report_manifest.json": "Machine-readable report file index",
    "REPORT_README.txt": "Human-readable report guide",
}

OUTPUT_TABLE_SPECS = [
    (
        "foundry_usage_reconciliation.xlsx",
        "summary/PT1M",
        "overview,minute comparison,Azure usage,status",
        "Customer-readable usage reconciliation workbook",
    ),
    (
        "usage_by_minute.csv",
        "PT1M",
        "minute_utc,rpm,input_tpm,output_tpm,total_tpm,status/cache",
        "TPM/RPM peaks and minute error investigation",
    ),
    (
        "summary.csv",
        "window",
        "family,deployment,request_total,input/output/total_tokens",
        "Whole-window Azure reconciliation totals",
    ),
    (
        "requests_by_status.csv",
        "PT1M",
        "time_utc,deployment,status_code,total",
        "Azure requests and status-code detail",
    ),
    (
        "token_usage.csv",
        "PT1M",
        "time_utc,deployment,metric_name,total",
        "Azure token metric detail",
    ),
    (
        "latency_capacity.csv",
        "PT1H",
        "time_utc,deployment,average,minimum,maximum",
        "Latency, availability, throughput, and capacity",
    ),
    (
        "new_api_logs.csv",
        "request",
        "created_at_utc,request_id,model,input/output/cache_tokens,status",
        "Privacy-reduced New API request detail",
    ),
    (
        "new_api_azure_comparison.csv",
        "PT1M",
        "bucket_start_utc,model,Azure/New API requests and tokens",
        "Minute New API versus Azure reconciliation",
    ),
    (
        "metric_inventory.csv",
        "metadata",
        "metric_name,query_status,interval,chunk_count,row_count",
        "Completeness, grain, adjustment, and error evidence",
    ),
]


def _csv_data_row_count(path: Path) -> int:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        return max(sum(1 for _ in reader) - 1, 0)


def format_output_table(report_dir: str | Path) -> list[str]:
    directory = Path(report_dir)
    rows = [
        (
            name,
            grain,
            (
                str(_csv_data_row_count(directory / name))
                if (directory / name).suffix.lower() == ".csv"
                else "-"
            ),
            fields,
            purpose,
        )
        for name, grain, fields, purpose in OUTPUT_TABLE_SPECS
        if (directory / name).is_file()
    ]
    headers = ("File", "Grain", "Rows", "Main fields", "Purpose")
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]

    def format_row(values: tuple[str, ...]) -> str:
        return " | ".join(
            value.ljust(widths[index]) for index, value in enumerate(values)
        )

    return [
        "Output tables:",
        format_row(headers),
        "-+-".join("-" * width for width in widths),
        *(format_row(row) for row in rows),
    ]


def write_report_guidance(
    report_dir: str | Path,
    *,
    start_time_utc: str,
    end_time_utc: str,
    azure_datapoints: int,
    new_api_status: str,
    new_api_records: int,
    usage_interval: str = "PT1M",
    auxiliary_interval: str = "PT1H",
) -> None:
    directory = Path(report_dir)
    status_text = {
        "success": "success",
        "failed": "failed; Azure files are still usable",
        "not_configured": "not configured",
    }.get(new_api_status, new_api_status)
    readme = f"""Foundry Usage report
====================

UTC window: {start_time_utc} to {end_time_utc}
Azure datapoints: {azure_datapoints}
Usage interval: {usage_interval}
Auxiliary interval: {auxiliary_interval}
New API status: {status_text}
New API records: {new_api_records}

Start here
----------
1. foundry_usage_reconciliation.xlsx - review the customer-readable overview and minute reconciliation.
2. diagnostics.txt - check errors, empty metrics, overlap, retries, and truncation.
3. summary.csv - review Azure request and token totals by family/deployment/model.
4. usage_by_minute.csv - review Azure TPM/RPM and status totals by UTC minute.
5. new_api_azure_comparison.csv - compare New API and Azure by UTC minute.
6. requests_by_status.csv and token_usage.csv - investigate detailed differences.
7. new_api_field_mapping.csv - understand how New API fields map to this report.

Important boundaries
--------------------
- Azure OpenAI and Models families are shown separately and must not be added together.
- New API model names are matched to Azure deployment first and Azure model second.
- Unmatched and ambiguous model rows are retained; the tool does not copy one New API total to multiple Azure deployments.
- Cache reads, generic cache writes, five-minute writes, and one-hour writes stay separate.
- New API quota is an internal accounting unit, not an Azure invoice amount.
- Azure Monitor metrics are aggregated and do not contain per-request prompts or error bodies.
"""
    (directory / "REPORT_README.txt").write_text(readme, encoding="utf-8")

    files = []
    for path in sorted(item for item in directory.rglob("*") if item.is_file()):
        relative = path.relative_to(directory).as_posix()
        files.append(
            {
                "path": relative,
                "description": REPORT_DESCRIPTIONS.get(path.name, "Supporting report file"),
                "bytes": path.stat().st_size,
            }
        )
    files.append(
        {
            "path": "report_manifest.json",
            "description": REPORT_DESCRIPTIONS["report_manifest.json"],
            "bytes": None,
        }
    )
    manifest = {
        "start_time_utc": start_time_utc,
        "end_time_utc": end_time_utc,
        "azure_datapoints": azure_datapoints,
        "usage_interval": usage_interval,
        "auxiliary_interval": auxiliary_interval,
        "new_api_status": new_api_status,
        "new_api_records": new_api_records,
        "files": files,
    }
    (directory / "report_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="foundry-usage",
        description="Collect Foundry usage metrics and optionally compare New API logs.",
    )
    parser.add_argument(
        "--time",
        help="Lookback window in hours (default: 720)",
    )
    parser.add_argument("--start", help="Exact UTC start: YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--end", help="Exact UTC end: YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--output", help="Report directory override")
    parser.add_argument("--new-api-url", help="Optional QuantumNous/New API base URL")
    parser.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    return parser


def _utc_epoch(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


def _append_report_diagnostic(report_dir: Path, message: str) -> None:
    with (report_dir / "diagnostics.txt").open("a", encoding="utf-8") as handle:
        handle.write(f"- {message}\n")


def generate_excel_report(
    report_dir: str | Path, *, new_api_status: str
) -> Path | None:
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


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        window_start, window_end = resolve_time_window(args.time, args.start, args.end)
        if window_start < datetime.now(timezone.utc) - timedelta(days=93):
            print(
                "Warning: the requested start is older than the typical 93-day "
                "Azure Monitor platform-metric retention.",
                file=sys.stderr,
            )
        ensure_azure_login()
        subscription = select_numbered(
            list_subscriptions(), title="Select Azure subscription"
        )
        subprocess.run(
            ["az", "account", "set", "--subscription", subscription.subscription_id],
            check=True,
        )
        account = select_numbered(
            list_accounts(subscription.subscription_id),
            title="Select Foundry/Azure OpenAI account",
        )
        config = make_audit_config(
            account.resource_id,
            start=metrics._iso_utc(window_start),
            end=metrics._iso_utc(window_end),
        )
        duration_hours = (window_end - window_start).total_seconds() / 3600
        print(
            f"UTC window: {config.start_time_utc} -> {config.end_time_utc} "
            f"({duration_hours:g} hours)"
        )
        print("Usage grain: PT1M; auxiliary grain: PT1H")
        print("Collecting Azure metrics; long minute windows are split into 7-day chunks...")
        credential = metrics.build_credential(config)
        result = metrics.collect_metrics(config, metrics.ArmMetricsClient(credential))
        report_dir = Path(args.output) if args.output else metrics._default_output_dir(config)
        report_dir = metrics.write_report(result, report_dir)

        new_api_status = "not_configured"
        new_api_records = 0
        write_new_api_field_mapping(report_dir)
        if args.new_api_url:
            try:
                print("Collecting New API administrator logs...")
                access_token = os.environ.get("NEW_API_ACCESS_TOKEN", "")
                if not access_token:
                    access_token = getpass.getpass("New API administrator access token: ")
                raw_logs = fetch_new_api_logs(
                    args.new_api_url,
                    access_token,
                    _utc_epoch(config.start_time_utc),
                    _utc_epoch(config.end_time_utc),
                    user_id=os.environ.get("NEW_API_USER_ID"),
                )
                normalized_logs = [normalize_new_api_log(item) for item in raw_logs]
                comparison_rows = build_new_api_azure_comparison(
                    normalized_logs, result.rows
                )
                write_new_api_outputs(report_dir, normalized_logs, comparison_rows)
                new_api_status = "success"
                new_api_records = len(normalized_logs)
            except AppError as exc:
                new_api_status = "failed"
                _append_report_diagnostic(
                    report_dir,
                    "New API collection failed; Azure results were retained: "
                    + str(metrics.sanitize_for_output(str(exc))),
                )

        generate_excel_report(report_dir, new_api_status=new_api_status)
        write_report_guidance(
            report_dir,
            start_time_utc=config.start_time_utc,
            end_time_utc=config.end_time_utc,
            azure_datapoints=len(result.rows),
            new_api_status=new_api_status,
            new_api_records=new_api_records,
        )
        print(f"Report written to: {report_dir.resolve()}")
        for line in format_output_table(report_dir):
            print(line)
        print(f"Start with: {report_dir.resolve() / 'REPORT_README.txt'}")
        return 0
    except (AppError, metrics.ConfigError) as exc:
        print(f"foundry-usage: {metrics.sanitize_for_output(str(exc))}", file=sys.stderr)
        return 2
    except (metrics.ArmApiError, subprocess.CalledProcessError) as exc:
        print(f"foundry-usage: Azure request failed: {metrics.sanitize_for_output(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
