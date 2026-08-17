#!/usr/bin/env python3
"""Create the customer-facing Foundry usage reconciliation workbook."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


WORKBOOK_NAME = "foundry_usage_reconciliation.xlsx"
MAX_EXCEL_DATA_ROWS = 1_048_573

DARK_BLUE = "2F5496"
LIGHT_BLUE = "D6E4F0"
PALE_YELLOW = "FFF2CC"
WARNING_RED = "C00000"
WARNING_FILL = "F4CCCC"
WHITE = "FFFFFF"
THIN_BLUE = "9EBCD3"
FONT_NAME = "Microsoft YaHei"

_BLOCKED_SOURCE_FIELDS = {
    "clientip",
    "client_ip",
    "ip",
    "ip_address",
    "subscription",
    "subscription_id",
    "resource_id",
    "full_resource_id",
    "request_id",
    "upstream_request_id",
    "user",
    "username",
    "user_name",
    "prompt",
    "response",
    "content",
}

_INTEGER_HINTS = (
    "request",
    "token",
    "tpm",
    "rpm",
    "count",
    "quota",
    "statuscode",
    "status_code",
    "total",
)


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


def _read_run_info(report_dir: Path) -> dict[str, str]:
    path = report_dir / "run_info.json"
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        key: str(payload.get(key) or "")
        for key in ("account_name", "start_time_utc", "end_time_utc")
    }


def _safe_table(
    headers: list[str], rows: list[list[object]]
) -> tuple[list[str], list[list[object]]]:
    indexes = [
        index
        for index, header in enumerate(headers)
        if str(header).strip().lower() not in _BLOCKED_SOURCE_FIELDS
    ]
    return (
        [headers[index] for index in indexes],
        [
            [row[index] if index < len(row) else None for index in indexes]
            for row in rows
        ],
    )


def _font(*, bold: bool = False, color: str = "000000", size: int = 10) -> Font:
    return Font(name=FONT_NAME, bold=bold, color=color, size=size)


def _thin_border() -> Border:
    side = Side(style="thin", color=THIN_BLUE)
    return Border(left=side, right=side, top=side, bottom=side)


def _style_title(worksheet, title: str, width: int) -> None:
    width = max(width, 5)
    worksheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=width)
    cell = worksheet.cell(row=1, column=1, value=title)
    cell.font = _font(bold=True, color=WHITE, size=15)
    cell.fill = PatternFill("solid", fgColor=DARK_BLUE)
    cell.alignment = Alignment(horizontal="left", vertical="center")
    worksheet.row_dimensions[1].height = 28


def _style_header(cell) -> None:
    cell.font = _font(bold=True, color=WHITE)
    cell.fill = PatternFill("solid", fgColor=DARK_BLUE)
    cell.border = _thin_border()
    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _set_widths(worksheet, headers: list[str], rows: Iterable[list[object]]) -> None:
    sample_rows = list(rows)[:200]
    for index, header in enumerate(headers, start=1):
        longest = len(str(header))
        for row in sample_rows:
            if index - 1 < len(row) and row[index - 1] is not None:
                longest = max(longest, len(str(row[index - 1])))
        worksheet.column_dimensions[get_column_letter(index)].width = min(
            max(longest + 4, 12), 45
        )


def _number_format(header: str, value: object) -> str:
    if not isinstance(value, (int, float)):
        return "General"
    normalized = header.replace("_", "").lower()
    if isinstance(value, int) or any(hint in normalized for hint in _INTEGER_HINTS):
        return "#,##0"
    return "#,##0.00"


def _write_status_panel(worksheet, title: str, detail: str) -> None:
    worksheet["A4"] = title
    worksheet["A4"].font = _font(bold=True, color=WARNING_RED, size=12)
    worksheet["A4"].fill = PatternFill("solid", fgColor=PALE_YELLOW)
    worksheet["A4"].border = _thin_border()
    worksheet["A5"] = detail
    worksheet["A5"].font = _font()
    worksheet["A5"].alignment = Alignment(wrap_text=True, vertical="top")
    worksheet.column_dimensions["A"].width = 88


def _write_table_sheet(
    worksheet,
    *,
    title: str,
    source_name: str,
    headers: list[str],
    rows: list[list[object]],
    max_data_rows: int,
) -> tuple[list[str], list[list[object]]]:
    safe_headers, safe_rows = _safe_table(headers, rows)
    effective_limit = min(max_data_rows, MAX_EXCEL_DATA_ROWS)
    rows_to_write = safe_rows[:effective_limit]
    width = max(len(safe_headers), 5)
    _style_title(worksheet, title, width)
    worksheet.sheet_view.showGridLines = False
    worksheet.freeze_panes = "A4"

    if len(safe_rows) > len(rows_to_write):
        status = (
            f"注意：Excel 仅写入 {len(rows_to_write):,}/{len(safe_rows):,} 行；"
            f"完整 CSV 请查看 {source_name}。"
        )
        status_fill = PALE_YELLOW
        status_color = WARNING_RED
    else:
        status = f"来源：{source_name}；完整明细仍以 CSV 为准。"
        status_fill = LIGHT_BLUE
        status_color = "000000"
    worksheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=width)
    notice = worksheet.cell(row=2, column=1, value=status)
    notice.font = _font(bold=len(safe_rows) > len(rows_to_write), color=status_color)
    notice.fill = PatternFill("solid", fgColor=status_fill)
    notice.alignment = Alignment(wrap_text=True, vertical="center")
    worksheet.row_dimensions[2].height = 25

    if not safe_headers:
        _write_status_panel(
            worksheet,
            "源文件不可用",
            f"未找到可读取字段，请检查 {source_name}；其他 CSV 报告仍可使用。",
        )
        return safe_headers, rows_to_write

    for column, header in enumerate(safe_headers, start=1):
        _style_header(worksheet.cell(row=3, column=column, value=header))
    worksheet.row_dimensions[3].height = (
        54 if any(len(str(header)) > 32 for header in safe_headers) else 38
    )

    for row_index, row in enumerate(rows_to_write, start=4):
        for column, value in enumerate(row, start=1):
            cell = worksheet.cell(row=row_index, column=column, value=value)
            cell.font = _font()
            cell.border = _thin_border()
            cell.alignment = Alignment(vertical="top", wrap_text=False)
            cell.number_format = _number_format(safe_headers[column - 1], value)

    last_row = 3 + len(rows_to_write)
    worksheet.auto_filter.ref = f"A3:{get_column_letter(len(safe_headers))}{last_row}"
    _set_widths(worksheet, safe_headers, rows_to_write)
    return safe_headers, rows_to_write


def _apply_warning(cell) -> None:
    cell.font = _font(bold=True, color=WARNING_RED)
    cell.fill = PatternFill("solid", fgColor=WARNING_FILL)


def _apply_usage_warnings(worksheet, headers: list[str], rows: list[list[object]]) -> None:
    for field in ("request_429", "request_5xx"):
        if field not in headers:
            continue
        column = headers.index(field) + 1
        for row_index, row in enumerate(rows, start=4):
            value = row[column - 1] if column - 1 < len(row) else None
            if isinstance(value, (int, float)) and value > 0:
                _apply_warning(worksheet.cell(row=row_index, column=column))


def _apply_request_warnings(worksheet, headers: list[str], rows: list[list[object]]) -> None:
    status_header = next(
        (header for header in headers if header.lower() in {"statuscode", "status_code"}),
        None,
    )
    if status_header is None:
        return
    column = headers.index(status_header) + 1
    for row_index, row in enumerate(rows, start=4):
        value = str(row[column - 1] if column - 1 < len(row) else "")
        if value == "429" or value.startswith("5"):
            _apply_warning(worksheet.cell(row=row_index, column=column))


def _apply_comparison_warnings(
    worksheet, headers: list[str], rows: list[list[object]]
) -> None:
    if not rows:
        return
    end_column = get_column_letter(len(headers))
    end_row = 3 + len(rows)
    red_fill = PatternFill("solid", fgColor=WARNING_FILL)
    red_font = Font(name=FONT_NAME, color=WARNING_RED)
    if "match_status" in headers:
        column = get_column_letter(headers.index("match_status") + 1)
        worksheet.conditional_formatting.add(
            f"A4:{end_column}{end_row}",
            FormulaRule(
                formula=[f'${column}4<>"matched"'],
                fill=red_fill,
                font=red_font,
            ),
        )
    for index, header in enumerate(headers, start=1):
        if not header.endswith("_difference_new_minus_azure"):
            continue
        column = get_column_letter(index)
        worksheet.conditional_formatting.add(
            f"{column}4:{column}{end_row}",
            FormulaRule(formula=[f"{column}4<>0"], fill=red_fill, font=red_font),
        )


def _overview_metric_block(
    worksheet,
    *,
    start_row: int,
    label: str,
    azure_column: str,
    new_api_column: str,
    new_api_configured: bool,
    family: str,
    family_label: str,
) -> None:
    labels = (
        f"Azure {family_label} {label}",
        f"New API（匹配 {family_label}）{label}",
        "差异（New API - Azure）",
        "差异率（以 New API 为基准）",
    )
    for offset, item in enumerate(labels):
        row = start_row + offset
        worksheet.cell(row=row, column=1, value=item)
        worksheet.cell(row=row, column=1).font = _font(bold=offset in {0, 1})
        worksheet.cell(row=row, column=1).border = _thin_border()
        worksheet.cell(row=row, column=1).fill = PatternFill(
            "solid", fgColor=LIGHT_BLUE if offset in {0, 1} else PALE_YELLOW
        )
        worksheet.cell(row=row, column=2).border = _thin_border()
    worksheet.cell(
        row=start_row,
        column=2,
        value=(
            f'=SUMIF(\'Azure分钟用量\'!B:B,"{family}",'
            f"'Azure分钟用量'!{azure_column}:{azure_column})"
        ),
    )
    if new_api_configured:
        worksheet.cell(
            row=start_row + 1,
            column=2,
            value=(
                f'=SUMIF(\'分钟对账\'!D:D,"{family}",'
                f"'分钟对账'!{new_api_column}:{new_api_column})"
            ),
        )
    else:
        worksheet.cell(row=start_row + 1, column=2, value="未配置")
    worksheet.cell(
        row=start_row + 2,
        column=2,
        value=(
            f'=IF(OR(B{start_row + 1}="",B{start_row}="",'
            f'ISTEXT(B{start_row + 1})),"",B{start_row + 1}-B{start_row})'
        ),
    )
    worksheet.cell(
        row=start_row + 3,
        column=2,
        value=(
            f'=IF(OR(B{start_row + 1}="",B{start_row + 1}=0,'
            f'ISTEXT(B{start_row + 1})),"",B{start_row + 2}/B{start_row + 1})'
        ),
    )
    for row in range(start_row, start_row + 4):
        value_cell = worksheet.cell(row=row, column=2)
        value_cell.font = _font(bold=row in {start_row, start_row + 1})
        value_cell.fill = PatternFill(
            "solid", fgColor=LIGHT_BLUE if row in {start_row, start_row + 1} else PALE_YELLOW
        )
        value_cell.number_format = "0.00%" if row == start_row + 3 else "#,##0"


def _write_models_summary(worksheet, *, new_api_configured: bool) -> None:
    worksheet.merge_cells("D15:H15")
    title = worksheet["D15"]
    title.value = "Models 指标（独立口径）"
    title.font = _font(bold=True, color=WHITE, size=11)
    title.fill = PatternFill("solid", fgColor=DARK_BLUE)
    title.alignment = Alignment(horizontal="left", vertical="center")
    headers = ["指标", "Azure Models", "New API（匹配 Models）", "差异", "差异率"]
    for column, header in enumerate(headers, start=4):
        _style_header(worksheet.cell(row=16, column=column, value=header))
    fields = (
        ("请求数", "G", "I"),
        ("输入 Token", "M", "M"),
        ("输出 Token", "N", "P"),
        ("总 Token", "O", "S"),
        ("缓存读取 Token", "Q", "V"),
        ("通用缓存写入 Token", "R", "Y"),
        ("5 分钟缓存写入 Token", "S", "AB"),
        ("1 小时缓存写入 Token", "T", "AE"),
    )
    for row, (label, azure_column, new_column) in enumerate(fields, start=17):
        worksheet.cell(row=row, column=4, value=label)
        worksheet.cell(
            row=row,
            column=5,
            value=(
                '=SUMIF(\'Azure分钟用量\'!B:B,"models",'
                f"'Azure分钟用量'!{azure_column}:{azure_column})"
            ),
        )
        worksheet.cell(
            row=row,
            column=6,
            value=(
                '=SUMIF(\'分钟对账\'!D:D,"models",'
                f"'分钟对账'!{new_column}:{new_column})"
                if new_api_configured
                else "未配置"
            ),
        )
        worksheet.cell(
            row=row,
            column=7,
            value=(
                f"=F{row}-E{row}"
                if new_api_configured
                else ""
            ),
        )
        worksheet.cell(
            row=row,
            column=8,
            value=(
                f'=IF(OR(F{row}="",F{row}=0,ISTEXT(F{row})),"",G{row}/F{row})'
                if new_api_configured
                else ""
            ),
        )
        for column in range(4, 9):
            cell = worksheet.cell(row=row, column=column)
            cell.font = _font(bold=column in {4, 5, 6})
            cell.border = _thin_border()
            cell.fill = PatternFill(
                "solid", fgColor=LIGHT_BLUE if column in {4, 5, 6} else PALE_YELLOW
            )
            cell.number_format = "0.00%" if column == 8 else "#,##0"

    worksheet["D27"] = "New API 匹配异常行"
    worksheet["E27"] = (
        '=COUNTIF(\'分钟对账\'!B:B,"*unmatched")+'
        'COUNTIF(\'分钟对账\'!B:B,"ambiguous*")'
        if new_api_configured
        else "未配置"
    )
    worksheet["D28"] = "New API 未匹配请求"
    worksheet["E28"] = (
        '=SUMIF(\'分钟对账\'!B:B,"new_api_unmatched",\'分钟对账\'!I:I)'
        if new_api_configured
        else "未配置"
    )
    worksheet.merge_cells("F27:H28")
    worksheet["F27"] = "非零时请下钻“分钟对账”，检查部署/模型匹配及差异列。"
    worksheet["F27"].alignment = Alignment(wrap_text=True, vertical="center")
    for row in (27, 28):
        for column in range(4, 9):
            cell = worksheet.cell(row=row, column=column)
            cell.font = _font(bold=column in {4, 5}, color=WARNING_RED)
            cell.fill = PatternFill("solid", fgColor=PALE_YELLOW)
            cell.border = _thin_border()


def _write_overview(worksheet, report_dir: Path, new_api_status: str) -> None:
    _style_title(worksheet, "Foundry 用量核对总览", 8)
    worksheet.sheet_view.showGridLines = False
    info = _read_run_info(report_dir)
    metadata = (
        ("UTC 开始", info.get("start_time_utc") or "未知"),
        ("UTC 结束", info.get("end_time_utc") or "未知"),
        ("Foundry 账户", info.get("account_name") or "未知"),
        (
            "New API 状态",
            {
                "success": "已采集",
                "failed": "采集失败，Azure 数据仍可用",
                "not_configured": "未配置",
            }.get(new_api_status, new_api_status),
        ),
    )
    for row, (label, value) in enumerate(metadata, start=3):
        worksheet.cell(row=row, column=1, value=label)
        worksheet.cell(row=row, column=2, value=value)
        worksheet.cell(row=row, column=1).font = _font(bold=True)
        worksheet.cell(row=row, column=1).fill = PatternFill("solid", fgColor=LIGHT_BLUE)
        for column in (1, 2):
            worksheet.cell(row=row, column=column).border = _thin_border()
            worksheet.cell(row=row, column=column).alignment = Alignment(vertical="center")

    configured = new_api_status == "success"
    blocks = (
        (8, "请求数", "G", "I"),
        (13, "输入 Token", "M", "M"),
        (18, "输出 Token", "N", "P"),
        (23, "总 Token", "O", "S"),
        (28, "缓存读取 Token", "Q", "V"),
        (33, "通用缓存写入 Token", "R", "Y"),
        (38, "5 分钟缓存写入 Token", "S", "AB"),
        (43, "1 小时缓存写入 Token", "T", "AE"),
    )
    for start_row, label, azure_column, new_column in blocks:
        _overview_metric_block(
            worksheet,
            start_row=start_row,
            label=label,
            azure_column=azure_column,
            new_api_column=new_column,
            new_api_configured=configured,
            family="azure_openai",
            family_label="OpenAI",
        )

    worksheet["D7"] = "Azure 请求状态"
    _style_header(worksheet["D7"])
    worksheet["E7"] = "Azure OpenAI"
    _style_header(worksheet["E7"])
    worksheet["F7"] = "Models"
    _style_header(worksheet["F7"])
    status_rows = (
        (8, "成功", "H"),
        (9, "429", "I"),
        (10, "其他 4xx", "J"),
        (11, "5xx", "K"),
        (12, "未分类", "L"),
    )
    for row, label, column in status_rows:
        worksheet.cell(row=row, column=4, value=label)
        worksheet.cell(
            row=row,
            column=5,
            value=(
                '=SUMIF(\'Azure分钟用量\'!B:B,"azure_openai",'
                f"'Azure分钟用量'!{column}:{column})"
            ),
        )
        worksheet.cell(
            row=row,
            column=6,
            value=(
                '=SUMIF(\'Azure分钟用量\'!B:B,"models",'
                f"'Azure分钟用量'!{column}:{column})"
            ),
        )
        for cell in (
            worksheet.cell(row=row, column=4),
            worksheet.cell(row=row, column=5),
            worksheet.cell(row=row, column=6),
        ):
            cell.font = _font(bold=label in {"429", "5xx"}, color=WARNING_RED if label in {"429", "5xx"} else "000000")
            cell.border = _thin_border()
            cell.fill = PatternFill("solid", fgColor=WARNING_FILL if label in {"429", "5xx"} else LIGHT_BLUE)
            cell.number_format = "#,##0"

    _write_models_summary(worksheet, new_api_configured=configured)

    worksheet.merge_cells("A49:H52")
    boundary = worksheet["A49"]
    boundary.value = (
        "口径边界：本文件用于 Azure Monitor 与可选 New API 的用量核对，不是 Azure 最终账单，"
        "也不计算客户 7 折、汇率或任何金额。完整证据请以同目录 CSV 与已脱敏原始输出为准。"
    )
    boundary.font = _font(bold=True, color=WARNING_RED)
    boundary.fill = PatternFill("solid", fgColor=PALE_YELLOW)
    boundary.border = _thin_border()
    boundary.alignment = Alignment(wrap_text=True, vertical="center")
    worksheet.row_dimensions[49].height = 48
    worksheet.column_dimensions["A"].width = 44
    worksheet.column_dimensions["B"].width = 24
    worksheet.column_dimensions["C"].width = 3
    worksheet.column_dimensions["D"].width = 20
    worksheet.column_dimensions["E"].width = 18
    worksheet.column_dimensions["F"].width = 24
    worksheet.column_dimensions["G"].width = 18
    worksheet.column_dimensions["H"].width = 18


def _write_field_guide(worksheet) -> None:
    headers = ["工作表", "来源", "颗粒度/范围", "主要内容", "说明或参考"]
    rows = [
        ["核对总览", "其他工作表公式", "查询窗口", "请求、Token、缓存与状态汇总", "不是 Azure 账单或折扣金额"],
        ["分钟对账", "new_api_azure_comparison.csv", "PT1M", "New API 与 Azure 每分钟差异", "部署优先匹配，模型名作为后备"],
        ["Azure分钟用量", "usage_by_minute.csv", "PT1M", "RPM、TPM、429/4xx/5xx 与缓存", "观测用量不等于配额或限流阈值"],
        ["请求状态", "requests_by_status.csv", "PT1M", "状态码、部署、模型、操作与返回维度", "敏感标识字段不会复制到工作簿"],
        ["字段说明", "工具内置说明", "元数据", "口径、边界、来源和二次开发提示", "完整数据始终保留在同目录 CSV"],
        ["PT1H 辅助指标", "latency_capacity.csv", "PT1H", "延迟、可用率、吞吐和容量", "未复制到工作簿；需要时查看 CSV"],
        ["指标族", "Azure Monitor", "按返回维度", "Azure OpenAI 与 Models 分开", "不得直接跨族相加"],
        ["缓存口径", "Azure Monitor / New API", "PT1M", "读取、通用写入、5 分钟写入、1 小时写入", "各类别保持分开"],
        ["行数上限", "Excel", "每张表", "超限时仅截断工作簿", "第 2 行显示警告；完整 CSV 不截断"],
        ["深度排查", "Azure Diagnostic Settings", "未来功能", "单请求日志、完整错误与关联分析", "需要客户先启用诊断日志；当前平台指标无法还原 Prompt/Response"],
        ["Azure 指标参考", "Microsoft Learn", "在线文档", "Azure OpenAI 监控指标", "https://learn.microsoft.com/azure/ai-services/openai/monitor-openai-reference"],
        ["Azure Monitor API", "Microsoft Learn", "在线文档", "Metrics REST API", "https://learn.microsoft.com/rest/api/monitor/metrics/list"],
        ["New API 字段", "QuantumNous/new-api", "开源源码", "日志模型与字段", "https://github.com/QuantumNous/new-api/blob/main/model/log.go"],
    ]
    _style_title(worksheet, "字段与口径说明", len(headers))
    worksheet.sheet_view.showGridLines = False
    worksheet.freeze_panes = "A4"
    worksheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(headers))
    worksheet["A2"] = "本页说明工作簿来源、颗粒度和排查边界；完整机器可读数据位于同目录 CSV。"
    worksheet["A2"].font = _font()
    worksheet["A2"].fill = PatternFill("solid", fgColor=LIGHT_BLUE)
    for column, header in enumerate(headers, start=1):
        _style_header(worksheet.cell(row=3, column=column, value=header))
    for row_index, row in enumerate(rows, start=4):
        for column, value in enumerate(row, start=1):
            cell = worksheet.cell(row=row_index, column=column, value=value)
            cell.font = _font()
            cell.border = _thin_border()
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    worksheet.auto_filter.ref = f"A3:E{3 + len(rows)}"
    widths = (22, 34, 16, 42, 78)
    for index, width in enumerate(widths, start=1):
        worksheet.column_dimensions[get_column_letter(index)].width = width


def write_usage_reconciliation_workbook(
    report_dir: str | Path,
    *,
    new_api_status: str,
    max_data_rows: int = 1_048_575,
) -> Path:
    """Write the presentation workbook from sanitized report artifacts."""

    directory = Path(report_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"Report directory does not exist: {directory}")
    if isinstance(max_data_rows, bool) or not isinstance(max_data_rows, int) or max_data_rows < 1:
        raise ValueError("max_data_rows must be a positive integer")

    usage_headers, usage_rows = _read_csv(directory / "usage_by_minute.csv")
    request_headers, request_rows = _read_csv(directory / "requests_by_status.csv")
    comparison_headers, comparison_rows = _read_csv(
        directory / "new_api_azure_comparison.csv"
    )

    workbook = Workbook()
    workbook.remove(workbook.active)
    overview = workbook.create_sheet("核对总览")
    comparison = workbook.create_sheet("分钟对账")
    usage = workbook.create_sheet("Azure分钟用量")
    requests = workbook.create_sheet("请求状态")
    guide = workbook.create_sheet("字段说明")

    _write_overview(overview, directory, new_api_status)

    if new_api_status == "success" and comparison_headers:
        safe_headers, safe_rows = _write_table_sheet(
            comparison,
            title="New API 与 Azure 分钟对账",
            source_name="new_api_azure_comparison.csv",
            headers=comparison_headers,
            rows=comparison_rows,
            max_data_rows=max_data_rows,
        )
        _apply_comparison_warnings(comparison, safe_headers, safe_rows)
    else:
        _style_title(comparison, "New API 与 Azure 分钟对账", 5)
        comparison.sheet_view.showGridLines = False
        comparison.freeze_panes = "A4"
        comparison.merge_cells("A2:E2")
        comparison["A2"] = "来源：new_api_azure_comparison.csv（仅配置 New API 时生成）"
        comparison["A2"].fill = PatternFill("solid", fgColor=LIGHT_BLUE)
        _write_status_panel(
            comparison,
            "New API 未配置" if new_api_status == "not_configured" else "New API 数据不可用",
            "Azure 用量工作表仍已生成；配置 --new-api-url 后可在相同 UTC 窗口进行分钟对账。",
        )

    safe_usage_headers, safe_usage_rows = _write_table_sheet(
        usage,
        title="Azure 每分钟用量",
        source_name="usage_by_minute.csv",
        headers=usage_headers,
        rows=usage_rows,
        max_data_rows=max_data_rows,
    )
    _apply_usage_warnings(usage, safe_usage_headers, safe_usage_rows)

    safe_request_headers, safe_request_rows = _write_table_sheet(
        requests,
        title="Azure 请求状态明细",
        source_name="requests_by_status.csv",
        headers=request_headers,
        rows=request_rows,
        max_data_rows=max_data_rows,
    )
    _apply_request_warnings(requests, safe_request_headers, safe_request_rows)
    _write_field_guide(guide)

    workbook.calculation.fullCalcOnLoad = True
    workbook.calculation.forceFullCalc = True
    workbook.calculation.calcMode = "auto"
    output_path = directory / WORKBOOK_NAME
    temp_path = directory / f"{WORKBOOK_NAME}.tmp"
    try:
        workbook.save(temp_path)
        temp_path.replace(output_path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return output_path
