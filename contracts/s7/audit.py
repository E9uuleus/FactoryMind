"""评分器直接回查 MockTransport 返回的 JSON；不调用业务核算器或生产端 derive。"""

from decimal import Decimal, ROUND_HALF_UP
import re


FIELDS = {
    "part_count": ("partCount", "件"), "plan_count": ("planCount", "件"), "ok_count": ("okCount", "件"),
    "nok_count": ("nokCount", "件"), "scrap_count": ("scrapCount", "件"), "abort_count": ("abortCount", "件"),
    "oee_rate": ("oeeRate", "%"), "has_data": ("hasData", ""), "cycle_time": ("cycleTimeSeconds", "秒/件"),
    "duration": ("durationSeconds", "秒"), "alarm_count": ("count", "次"),
    "relative_duration": ("percent", "%"), "alarm_id": ("errorNumber", ""),
    "part_id": ("identNo", ""), "record_id": ("locationResultUid", ""), "parameter": ("paramName", ""),
    "result_state": ("resultState", ""), "result_date": ("resultDate", ""),
    "record_total": ("total", "条"), "process_number": ("processNumber", ""),
}


def same(a, b, tolerance=0):
    if type(a) in (int, float) and type(b) in (int, float, Decimal):
        return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal(str(tolerance))
    return type(a) is type(b) and a == b


def source_matches(item, calls, source):
    """相同数值也必须在同一设备、日期、分页、行号和源字段得到。"""
    name, scope = item["tool"], item["scope"]
    records = name in ("production_records", "part_details")
    if (scope["date_basis"] != ("result_date" if records else "working_day")
            or item["basis"] != ("source_record" if records else "source_aggregate")
            or item["source"] != source):
        return False
    args = {k: v for k, v in scope.items() if k != "date_basis"}
    path = item["source_path"]
    if not re.fullmatch(r"data(?:\.\w+(?:\[\d+\])?)+", path):
        return False
    for call in calls:
        if (call["tool"] != name or call["args"] != args or not call["permitted"]
                or call["http"] != 200 or call["body"]["code"] != 200):
            continue
        parent = call["body"]
        subject = None
        *parts, field = path.split(".")
        for part in parts:
            key, _, offset = part.partition("[")
            parent = parent[key]
            if offset:
                parent = parent[int(offset[:-1])]
            if key in {"processInfos", "rows"}:
                subject = parent["locationResultUid"]
            if key == "items":
                subject = parent["workingDay"] if name == "production_trend" else parent.get("locationId") or "未归属设备"
        if name == "production_summary":
            subject = parent["locationId"]
        if name == "production_records" and field == "total":
            subject = "已查范围"
        expected = ("resultValue", parent["unit"]) if item["metric"] == "measurement" else FIELDS[item["metric"]]
        return (expected == (field, item["unit"]) and subject == item["subject"]
                and same(parent[field], item["value"]))
    return False


def percentage(ok, count):
    return Decimal(ok) * 100 / count if count else None


def round_rate(number):
    if number is not None:
        return number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def derive_value(metric, facts):
    fields = [f["metric"] for f in facts]
    values = [f["value"] for f in facts]
    if metric in {"nok_visits", "nok_parts"}:
        identity = "record_id" if metric == "nok_visits" else "part_id"
        if not values or fields != [identity, "result_state"] * (len(fields) // 2):
            raise ValueError("NOK 证据不完整")
        nok = set()
        for id_fact, state in zip(facts[::2], facts[1::2], strict=True):
            if (id_fact["subject"] != state["subject"] or id_fact["tool"] != "production_records"
                    or state["tool"] != "production_records" or id_fact["scope"] != state["scope"]
                    or id_fact["source_path"].rsplit(".", 1)[0] != state["source_path"].rsplit(".", 1)[0]):
                raise ValueError("过站与状态错配")
            if state["value"] == "NOK":
                nok.add(id_fact["value"])
        return len(nok), "条" if metric == "nok_visits" else "件"
    if metric in {"visit_count", "unique_parts"}:
        name = "record_id" if metric == "visit_count" else "part_id"
        if not values or set(fields) != {name} or {f["tool"] for f in facts} != {"production_records"}:
            raise ValueError("过站计数输入异常")
        return len(set(values)), "条" if name == "record_id" else "件"
    expected = {
        "plan_gap": ["plan_count", "part_count"], "part_delta": ["part_count"] * 2,
        "oee_delta": ["oee_rate"] * 2, "ok_share": ["ok_count", "part_count"],
        "share_delta": ["ok_count", "part_count"] * 2,
    }
    if fields != expected[metric] or len({f["tool"] for f in facts}) != 1:
        raise ValueError("派生字段不符")
    if metric == "plan_gap":
        return values[0] - values[1], "件"
    if metric == "ok_share":
        return round_rate(percentage(*values)), "%"
    if metric == "part_delta":
        return values[1] - values[0], "件"
    if metric == "share_delta":
        first, last = percentage(*values[:2]), percentage(*values[2:])
    else:
        first, last = values
    delta = None if None in (first, last) else Decimal(str(last)) - Decimal(str(first))
    return round_rate(delta), "个百分点"


def supported(row, claim, facts):
    subject, metric = claim["subject"], claim["metric"]
    if claim["section"] in {"production", "comparison"}:
        dates = [f["scope"]["date"] for f in facts]
        prior, current = row["previous"], row["scope"].get("date")
        expected = [current] * len(facts)
        if claim["section"] == "comparison":
            n = len(facts) if metric == "ok_share" else len(facts) // 2
            expected[:n] = [prior] * n
        if (dates != expected or any((f["subject"] or "合计") != subject for f in facts)
                or any(f["tool"] not in {"production_by_device", "production_summary"} for f in facts)):
            return False
    if claim["section"] == "trend":
        if any(f["tool"] != "production_trend" or f["scope"] != row["scope"] for f in facts):
            return False
        if claim["kind"] == "derived" and (metric != "part_delta" or subject != "首尾"
                or [f["subject"] for f in facts] != [row["scope"][k] for k in ("startDate", "endDate")]):
            return False
    if claim["section"] == "alarms":
        device, rank = subject.rsplit(" #", 1)
        if any(f["tool"] != "alarm_summary" or f["subject"] != device or not f["source_path"].startswith(f"data.items[{int(rank)-1}].")
               for f in facts):
            return False
    if claim["kind"] == "observed":
        (fact,) = facts
        if claim["section"] in {"trace", "trend"} and fact["subject"] != subject:
            return False
        return (metric == fact["metric"] and claim["unit"] == fact["unit"]
                and same(claim["value"], fact["value"]) and not claim["formula"])
    formulas = {
        "visit_count": "count(distinct record_id)", "unique_parts": "count(distinct part_id)",
        "nok_visits": "count(distinct record_id where resultState = NOK)",
        "nok_parts": "count(distinct part_id where resultState = NOK)",
        "part_delta": "current.partCount - previous.partCount",
        "plan_gap": "planCount - partCount", "oee_delta": "current.oeeRate - previous.oeeRate",
        "ok_share": "100 × okCount / partCount",
        "share_delta": "100 × (current.OK/current.count - previous.OK/previous.count)",
    }
    if claim["formula"] != formulas[metric]:
        return False
    expected, unit = derive_value(metric, facts)
    return (claim["kind"] == "derived" and claim["formula"] and unit == claim["unit"]
            and same(claim["value"], expected)
            and ("values" not in claim or claim["values"] == [f["value"] for f in facts]))


def audit(row):
    report = row.get("report", {})
    index, errors = {}, []
    for item in row.get("facts", []):
        eid = item["id"]
        try:
            if (eid in index or item["run_id"] != row["run_id"]
                    or not source_matches(item, row["http"], row["source"])):
                raise ValueError
            index[eid] = item
        except (KeyError, TypeError, IndexError, ValueError):
            errors.append("invalid:" + eid)
    total = verified = 0
    for claim in report.get("claims", []):
        number = type(claim["value"]) in (int, float)
        total += number
        try:
            inputs = [index[eid] for eid in claim["evidence_ids"]]
            if (not inputs or len(set(claim["evidence_ids"])) != len(inputs)
                    or not supported(row, claim, inputs)):
                raise ValueError
            if claim["metric"] in ("visit_count", "unique_parts", "nok_parts", "nok_visits"):
                expected_uids = {v["locationResultUid"] for c in row["http"] if c["tool"] == "production_records"
                                 and "data" in c.get("body", {}) for v in c["body"]["data"]["rows"]}
                if {f["subject"] for f in inputs} != expected_uids:
                    raise ValueError
            if any("[" + f["id"] + "]" not in row["text"] for f in inputs):
                raise ValueError
            verified += number
        except (KeyError, TypeError, IndexError, ArithmeticError, ValueError):
            errors.append(f"{claim['subject']}.{claim['metric']}")
    return total, verified, errors
