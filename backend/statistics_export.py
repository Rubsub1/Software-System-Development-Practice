"""从同一运行的只读查询结果生成统计工作簿。"""

from collections import Counter
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


def _sheet(book, title, headers, rows, widths=None):
    sheet = book.create_sheet(title)
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    sheet.row_dimensions[1].height = 24
    heading = Font(bold=True, color="FFFFFF")
    navy = PatternFill("solid", fgColor="214F84")
    stripe = PatternFill("solid", fgColor="EDF4FA")
    labels = []
    for col, header in enumerate(headers, 1):
        sheet.column_dimensions[get_column_letter(col)].width = (widths or {}).get(header, 15)
        cell = WriteOnlyCell(sheet, header)
        cell.font, cell.fill = heading, navy
        labels.append(cell)
    sheet.append(labels)

    last = 1
    for last, row in enumerate(rows, 2):
        cells = []
        for header, value in zip(headers, row, strict=True):
            if header == "完成率":
                # API 的百分数为 0–100，Excel 存储比例。
                value = "不适用" if value is None else value / 100
            cell = WriteOnlyCell(sheet, "无" if value is None else value)
            if isinstance(value, str):
                # 包括以等号开头的运行编号、校名和姓名，全部写成文本。
                cell.data_type = "s"
            if header == "完成率":
                cell.number_format = "0.00%"
            if last % 2 == 0:
                cell.fill = stripe
            cells.append(cell)
        sheet.append(cells)
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last}"


def _batch_rows(plans):
    batches = {batch: Counter() for batch in range(1, 5)}
    for plan in plans:
        for field in ("initial_quota", "transferred_in", "transferred_out", "admitted_count", "remaining_quota"):
            batches[plan["batch"]][field] += plan[field]
    for batch, counts in batches.items():
        effective = counts["initial_quota"] + counts["transferred_in"]
        admitted = counts["admitted_count"]
        yield (batch, counts["initial_quota"], counts["transferred_in"], counts["transferred_out"],
               effective, admitted, round(100 * admitted / effective, 2) if effective else None,
               counts["remaining_quota"])


def statistics_workbook(run_id: str, version: str, rules: dict, totals: dict, plans: list[dict]) -> bytes:
    book = Workbook(write_only=True)
    _sheet(book, "总体统计",
           ("运行编号", "数据版本", "最低控制线 L", "第一梯度线 G1", "梯度间隔 Δ", "计划条数",
            "初始名额", "考生人数", "录取人数", "未录取人数", "完成率", "剩余名额"),
           [(run_id, version, rules["L"], rules["G1"], rules["delta"], totals["plan_count"],
             totals["initial_quota_total"], totals["admitted_total"] + totals["unadmitted_total"],
             totals["admitted_total"], totals["unadmitted_total"], totals["completion_rate"],
             totals["remaining_total"])],
           {"运行编号": 46, "数据版本": 80, "第一梯度线 G1": 19, "最低控制线 L": 18})
    _sheet(book, "学校统计",
           ("高中编号", "高中名称", "初始名额", "录取人数", "完成率", "剩余名额"),
           ((s["school_id"], s["school_name"], s["initial_quota"], s["admitted_count"],
             s["completion_rate"], s["remaining_quota"]) for s in totals["schools"]),
           {"高中名称": 30})
    _sheet(book, "批次统计",
           ("批次", "初始名额", "转入", "转出", "有效名额", "录取人数", "完成率", "剩余名额"),
           _batch_rows(plans))
    _sheet(book, "计划明细",
           ("计划编号", "高中名称", "所属初中", "批次", "计划类别", "初始名额", "转入", "转出",
            "有效名额", "录取人数", "完成率", "剩余名额", "最低录取分", "末位考生编号",
            "末位考生", "末位总分", "志愿序号", "同分序号"),
           ((p["plan_id"], p["school_name"], p["middle_school_name"] or "不适用", p["batch"],
             p["category"], p["initial_quota"], p["transferred_in"], p["transferred_out"],
             p["effective_quota"], p["admitted_count"], p["completion_rate"], p["remaining_quota"],
             p["min_score"], p["last_student_id"], p["last_student_name"], p["last_score"],
             p["last_pref_no"], p["last_tie_no"]) for p in plans),
           {"高中名称": 30, "所属初中": 30, "末位考生编号": 18, "末位考生": 20})
    _sheet(book, "分数分布",
           ("分数区间", "考生人数", "录取人数", "未录取人数"),
           ((b["score_range"], b["students"], b["admitted"], b["unadmitted"])
            for b in totals["score_distribution"]))
    out = BytesIO()
    book.save(out)
    return out.getvalue()
