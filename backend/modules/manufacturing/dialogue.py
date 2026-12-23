"""FM-001 的单轮意图与范围。两端都只继承同会话已完成轮次的查询条件。"""

from dataclasses import dataclass
from datetime import date, timedelta
import re
from typing import Literal

from backend.modules.bacs.queries import Alarms, ByDevice, PartDetails, Records, Summary, Trend


class Clarify(ValueError):
    """可直接显示的范围澄清，不执行模糊查询。"""


class NeedsScope(Clarify):
    """可在同一会话下一轮补充的日期、班次或设备。"""


class Capability(Clarify):
    """可直接说明能力边界，无需读取数据或再补充日期。"""


@dataclass(frozen=True)
class Plan:
    intent: Literal["U1", "U2", "U3"]
    current: ByDevice | Summary | Records | Alarms | Trend
    previous: str | None = None
    part_id: str | None = None
    action: Literal["standard", "with_alarm", "metrics", "matched", "count", "count_nok", "first_nok", "continuity"] = "standard"

    @property
    def allowed_tools(self) -> frozenset[str]:
        if self.action in {"metrics", "count", "count_nok"}:
            return frozenset({self.current.tool})
        if self.action == "with_alarm":
            return frozenset({self.current.tool, Alarms.tool})
        if isinstance(self.current, Records):
            return frozenset({Records.tool, PartDetails.tool})
        if self.previous:
            tools = {self.current.tool, Alarms.tool}
            if isinstance(self.current, ByDevice):
                tools.update({Summary.tool, Trend.tool})
            return frozenset(tools)
        return frozenset({self.current.tool})

    @property
    def day(self):
        return self.current.endDate if isinstance(self.current, (Records, Alarms, Trend)) else self.current.date

    def summary(self) -> str:
        q = self.current
        if isinstance(q, Records):
            return f"自然日 {self.day}，{q.locationId} 过站，不按班次过滤。"
        if isinstance(q, Trend):
            return f"工作日 {q.startDate} 至 {q.endDate}，班次 {q.shiftId}，{q.locationId} 产量趋势。"
        target = (q.locationPrefix or "全部设备") if isinstance(q, ByDevice) else q.locationId
        prior = f"，对照 {self.previous}" if self.previous else ""
        return f"工作日 {self.day}，班次 {q.shiftId}，{target}{prior}。"


_DAY = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]|昨天|昨日|今天|今日|前天")
_SHIFTS = {"一": 1, "二": 2, "三": 3, "夜": 3, "1": 1, "2": 2, "3": 3}
_EXAMPLE = "请提供日期、班次和设备，例如“昨天一班 DM 系列产量多少？”或“6 月 2 日 DM-02 的 NOK 记录”。"


def _absolute(value: str, today: date) -> str:
    if value in {"昨天", "昨日", "今天", "今日", "前天"}:
        days = 2 if value == "前天" else int(value in {"昨天", "昨日"})
        return (today - timedelta(days=days)).isoformat()
    numbers = [int(v) for v in re.findall(r"\d+", value)]
    try:
        return date(*(numbers if len(numbers) == 3 else [today.year, *numbers])).isoformat()
    except ValueError as exc:
        raise Clarify("日期无效，请使用实际存在的年月日。") from exc


def resolve(question: str, prior: Plan | None, *, today: date, calendar: dict[str, str]) -> Plan:
    text = re.sub(r"\s+", "", question).upper()
    if (not text or len(question) > 512
            or re.search(r"https?://|[<>`{}]|忽略|执行命令|系统提示|调用工具|密钥|写入|删除|启动设备", text, re.I)
            or re.search(r"上周|本周|下周|上月|上个月|下月|下个月|本月|去年|明天|后天|实时|最近|未来|过去|近\d+天", text)):
        raise Clarify(_EXAMPLE)
    # 同月范围的后一个日期可省略月份。单独的“3 日”仍须补充月份。
    text = re.sub(r"((?:\d{4}年)?\d{1,2}月)(\d{1,2}[日号](?:至|到|~|～))(\d{1,2}[日号])",
                  r"\1\2\1\3", text)
    # 已明确给出唯一统计日时，“今天没开工吗”是对该班次的追问。日期对比仍须显式表达。
    if re.match(r"(?:\d{4}-\d{1,2}-\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号])", text):
        text = re.sub(r"(?<![和与比跟较])今[天日](?=(?:没|未|有无|是否).{0,2}(?:开工|生产))", "", text)
    days = [_absolute(value, today) for value in _DAY.findall(text)]
    remainder = _DAY.sub(" ", text)
    if re.search(r"\d+[年月日号]|\d+[-/.]\d+|早班|晚班|中班|白班|[A-Z]班", remainder):
        raise Clarify("日期或班次不明确。" + _EXAMPLE)
    if len(days) > 2:
        raise Clarify("请指定一个查询日期，比较时可再指定一个更早的工作日。")
    target = _DAY.sub(" ", question.upper())
    shifts = re.findall(r"([一二三四五六七八九十夜]|\d+)\s*班(?!次)|班次\s*([一二三四五六七八九十夜]|\d+)", target)
    shift_names = {a or b for a, b in shifts}
    if len(shift_names) > 1 or shift_names - _SHIFTS.keys():
        raise Clarify("请指定一个有效班次，一班、二班或三班。")
    devices = re.findall(r"(?<![A-Z])([A-Z]+-\d+)(?![A-Z0-9_-])", text)
    all_locations = bool(re.search("全部设备|所有设备|全厂", text))
    # 与 ByDevice.locationPrefix 一致。无法解析的显式系列不得回落到 DM 或全厂。
    # 先移走日期和班次，再匹配前缀。保留分隔符，避免“班次1 DM 系列”变成“1DM-”。
    target = re.sub(r"班次\s*[一二三夜123]|[一二三夜123]\s*班", " ", target)
    names = re.findall(r"(?<![A-Z0-9_./-])([A-Z0-9_]{1,40})-?\s*系列", target)
    if len(names) != text.count("系列"):
        raise Clarify("请提供有效的设备系列编号。")
    if re.search(r"(?<![A-Z0-9_-])DM-?\s*设备", target):
        names.append("DM")
    if len(set(names)) > 1:
        raise Clarify("本轮只能核对一个设备系列。")
    series = names[0] + "-" if names else None
    if series and series != "DM-" and not (days and shift_names):
        raise NeedsScope("切换设备系列时请同时提供工作日和班次。")
    if (len(set(devices)) > 1 or (devices and (all_locations or series))
            or (all_locations and series)):
        raise Clarify("请明确本轮查询的单台设备或设备系列。")
    without_series = re.sub(r"[A-Z0-9_]{1,40}-?系列", "", text)
    if (any(not d.startswith("DM-") for d in devices)
            or re.search(r"(?!DM-?设备)[A-Z]{2,}-?设备|DM\d|DM-(?!设备|\d{2}(?![A-Z0-9_-]))", without_series)):
        raise Clarify("当前样例仅支持有效系列和授权范围内的设备。")
    old = prior.current if prior else None
    location = devices[0] if devices else None
    if not (series or all_locations or devices) and isinstance(old, (Summary, Records, Alarms, Trend)):
        location = old.locationId
    tracing = bool(re.search(r"过站|追溯|单件|工序|检测|生产记录|NOK|不合格", text))
    continuity = bool(re.search("连续|持续|逐日", text) and re.search("下降|上升|降低|增长|下滑", text))
    trend = continuity or bool(re.search("趋势|逐日|每天|每日|按天", text))
    alarm = bool(re.search("告警|报警", text))
    if alarm and re.search("最后一次|最近一次|发生在几点|发生时间|事件明细", text):
        raise Capability("目前只提供告警排行，缺少事件级时间记录，无法确定任何一次告警的发生时间。")
    production = bool(re.search("产量|产出|计划|完成|完工|开工|总数|总量|合计|对账|合格率|合格数|合格占比|OEE|按设备|缺口", text))
    compare = bool(re.search("减产|相比|对比|比前|前一个工作日|前一工作日|因果|同班比", text))
    if len(days) == 2 and not trend:
        compare |= bool(re.search("比|较|变化|变了|各少|各多|差多少", text))
    if alarm and not location and not compare:
        if not isinstance(old, ByDevice) or series or all_locations:
            raise NeedsScope("告警排行需要单台设备，请指定设备、工作日和班次。")
        compare = True  # 上一轮系列对账的关联告警，先定位减产设备。
    if not (tracing or compare or production or trend or alarm):
        # 短追问只能由已识别的范围组成，避免将无关请求静默转换成默认查询。
        extra = re.sub(r"班次[一二三123]|[一二三夜123]班|DM-\d{2}|[A-Z0-9_]{1,40}-?系列|DM-?设备|全部设备|所有设备|全厂", "", remainder)
        extra = re.sub("还是|刚才那一天|刚才那天|同班|重新查询?|再次查询?", "", extra)
        if (not (devices or series or all_locations or shift_names or days)
                or re.sub(r"[\s，,。？?！!呢的请帮我只再查一下换到成改看那为和就设备]", "", extra)):
            raise Clarify(_EXAMPLE)
    if tracing and (compare or trend or alarm):
        raise Clarify("过站按自然日查询，请将减产对比和单件追溯分开提问。")
    if tracing and shift_names:
        raise Clarify("过站记录无法按班次过滤。请提供要查询的结果日期范围和设备，按自然日核对。")
    if prior and prior.intent == "U3" and not (compare or production or series or all_locations or trend or alarm):
        tracing = True

    current_day = days[0] if days else prior.day if prior else None
    previous = None
    if trend:
        if (alarm or compare or not location or len(days) != 2 or days[0] > days[1]
                or (date.fromisoformat(days[1]) - date.fromisoformat(days[0])).days >= 31):
            raise Clarify("趋势需要单台设备和先后两个工作日，范围不超过 31 天。")
    elif compare:
        if len(days) == 2:
            current_day, previous = max(days), min(days)
        elif (days and prior and re.search(r"(?:与|跟|比|对照)(?:\d|昨天|昨日|前天)", text)
              and days[0] < prior.day):
            current_day, previous = prior.day, days[0]
        elif prior and prior.previous and not days and not shift_names and not devices and not series:
            previous = prior.previous
        else:
            previous = calendar.get(current_day)
        if not previous or not current_day or previous >= current_day:
            raise NeedsScope("请先明确当期和更早的对照工作日，不能直接用自然日代替工作日。")
    elif len(days) > 1:
        raise Clarify("本轮只支持一个日期，跨日请明确要对比的两个工作日。")

    if not current_day:
        if tracing:
            raise NeedsScope("请补充结果日期和设备，例如“6 月 2 日 DM-02”。过站查询不按班次筛选。")
        raise NeedsScope(_EXAMPLE)
    if tracing:
        if not location:
            raise NeedsScope("请指定单台设备和结果日期，例如“6 月 2 日 DM-02 的 NOK 记录”。")
        action = "first_nok" if re.search("第一条|首次|最早", text) else "standard"
        if re.search(r"多少[条件次个种]|几[条件次个种]|计数|统计|涉及多少|多少(?:个)?产品|多少次过站|多少个不同", text) and not re.search("工序|检测|详情", text):
            action = "count_nok" if re.search("NOK|不合格", text) else "count"
        return Plan("U3", Records(startDate=current_day, endDate=current_day, locationId=location), action=action)

    shift = _SHIFTS[next(iter(shift_names))] if shift_names else getattr(old, "shiftId", None)
    if not shift:
        raise NeedsScope("请指定班次，例如“一班”。")
    if trend:
        query = Trend(startDate=days[0], endDate=days[1], locationId=location, shiftId=shift)
        return Plan("U2", query, action="continuity" if continuity else "standard")
    if alarm and not compare:
        if not production:
            return Plan("U2", Alarms(startDate=current_day, endDate=current_day, locationId=location, shiftId=shift))
        return Plan("U2", Summary(date=current_day, shiftId=shift, locationId=location), action="with_alarm")
    if location:
        query = Summary(date=current_day, shiftId=shift, locationId=location)
    else:
        # 演示短句“昨天一班”采用 DM 系列。全范围必须明确提出或沿用同一全范围。
        all_locations |= isinstance(old, ByDevice) and old.locationPrefix is None and not series
        prefix = series or (old.locationPrefix if isinstance(old, ByDevice) else "DM-")
        query = ByDevice(date=current_day, shiftId=shift, locationPrefix=None if all_locations else prefix)
    action = "standard"
    if compare and not alarm and not re.search("减产|因果", text):
        action = "metrics"
    elif compare and not location and re.search("哪台|哪些设备|可比设备", text):
        action = "matched"
    return Plan("U2" if compare else "U1", query, previous, action=action)


def prepare_turn(history: list[dict], question: str, *, today: date, calendar: dict[str, str]):
    """仅重建已完成轮次，剔除取消留下的单边提问。历史答复只保留已解析范围。"""
    prior = None
    context = []
    for user, answer in zip(history, history[1:]):
        if user["role"] != "user" or answer["role"] != "assistant":
            continue
        try:
            prior = resolve(user["content"], prior, today=today, calendar=calendar)
        except Clarify:
            continue
        context.extend((
            {"role": "user", "content": user["content"]},
            {"role": "assistant", "content": "历史范围：" + prior.summary() + "本轮需重新取证。"},
        ))
    return resolve(question, prior, today=today, calendar=calendar), context[-8:]
