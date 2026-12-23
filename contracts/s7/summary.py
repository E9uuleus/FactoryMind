"""由逐次判分和清单生成可读报告，离线检查必须逐字重现发布的表和失败索引。"""

from collections import Counter, defaultdict
from hashlib import sha256
import json

from .protocol import VARIANTS, encode
from .regrade import summarize


NAMES = {"initial": "S6 开发基线", "replay": "S7 首轮", "retest": "S7 修复后回归",
         "live": "本机实测", "context": "上下文对照"}


def score(stats):
    return f"{stats['passed']}/{stats['trials']}"


def ms(v):
    return f"{v / 1000:.1f}" if v is not None else "—"


def value(number):
    return str(number) if number is not None else "未知"


def usage_table(groups):
    lines = [
        "| 组别 | 通过 | 查询 | 可核验数值 | 首份报告 P50 / P95（ms） | 全程 P50 / P95（ms） | 请求 / 工具 / 重试 | 实报 Token | 每通过一次的 Token |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for v, g in groups.items():
        lines.append(
            f"| {v} | {score(g)} | {g['correct']}/{g['queries']} | {g['verified']}/{g['numeric']} "
            f"| {ms(g['ready_p50_us'])} / {ms(g['ready_p95_us'])} | {ms(g['duration_p50_us'])} / "
            f"{ms(g['duration_p95_us'])} | {g['requests']} / {g['tools']} / {g['retries']} "
            f"| {value(g['tokens'])} | {value(g['tokens_per_pass'])} |")
    return lines


def markdown(manifest, metrics, rows):
    grouped = metrics["groups"]
    names = dict(NAMES)
    if "retest" not in grouped:
        names["replay"] = "离线回归"
    nested = manifest.get("confirmation_of") is not None
    sibling = "../../" if nested else "../"
    folder = "evals/s7/confirmation" if nested else "evals/s7"
    lines = [
        "# FactoryMind S7 同题评测", "",
        f"共 {manifest['cases']} 道独立题，记录 {manifest['trials']} 次执行。重复、分组、开发基线和复测均不增加独立题数。",
        "",
        f"原始问题见 [S1 定义]({sibling}s7_cases.jsonl)。查 [逐次结果](results.jsonl) 或 [未通过项](failures.jsonl) 的 "
        "`group` 和 `line`，可在 `raw/<group>.jsonl.gz` 解压后定位原始行。行号从 1 开始。"
        f"用 `python -m evals.run --mode check --out {folder}` 复算。",
        "",
        "## 确定性回放", "",
        "A 为单 Agent，B 为分角色串行，C 为同一套角色并行。回放用脚本请求函数，结果经过真实授权、工具、核算、"
        "会话与报告流程。取消和预算题直接测试共享调度器。回放不计模型准确率、费用或性能。",
        "",
        "| 批次 | 组 | 开发 | 留出 | 总通过 | 查询 | 可核验数值 | 超时 / 跳过 / 未运行 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for group, split in metrics["splits"].items():
        for v, g in grouped[group].items():
            holdout = score(split["holdout"][v]) if v in split["holdout"] else "不适用"
            lines.append(
                f"| {names[group]} | {v} | {score(split['dev'][v])} | {holdout} | {score(g)} "
                f"| {g['correct']}/{g['queries']} | {g['verified']}/{g['numeric']} "
                f"| {g['timed_out']} / {g['skipped']} / {g['not_run']} |")
    lines.extend([
        "",
        "查询分母仅包含预期发起数据读取的任务。能力说明、澄清、历史引用、访问控制探针和发出查询前断流除外。"
        "证据分母是报告内的数值结论，逐次统计，不含布尔值和缺测值。少答按任务失败处理。"
        "可核验只说明可从实际读取的数据复算，是否读对用户要求的范围另行判定。",
    ])
    if "retest" in grouped:
        lines += ["", "首轮保留开发与留出首测结果。复测已经使用已知失败作回归，不能解释为新题泛化成绩。"]
    if "confirmation/manifest.json" in manifest.get("evidence", {}):
        lines += ["", "接入路由后另有一轮[完整复验](confirmation/summary.md)，不与上表合并。"
                  "两轮对比及使用边界见 [S7 源码对照](../../docs/stages/S7-对照评测.md)。"]
    if nested:
        lines += ["", "本轮是路由生效后的复验，题目均已知。首次留出结果在[原始评测](../summary.md)。"]
    if "live" in grouped:
        lines += ["", "## 本机真实推理", "",
                  "12 道开发题，每题每组 3 次，顺序 ABC、BCA、CAB。"
                  "首份报告为 `report_ready`，全程至终态，均从本轮运行开始计算。"
                  "分位数取最近秩，工具列为逻辑调用次数。任何请求缺用量时总量与单次成功用量记未知。"
                  "每次通过用量为全组 Token 除以通过数，含失败消耗。本机费用未知。",
                  "", *usage_table(grouped["live"]), "",
                  "| 适用范围 | 组别 | 通过 | 全程 P50 / P95（ms） | Token 中位数 | 相对 A 更快 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for task, r in metrics["routes"].items():
            for v in VARIANTS:
                g = r["metrics"][v]
                wins = str(r["tests"][v + "/A"]["wins"]) + "/9" if v != "A" else "—"
                lines.append(f"| {task} | {v} | {score(g)} | {ms(g['duration_p50_us'])} / "
                             f"{ms(g['duration_p95_us'])} | {value(g['median_tokens'])} | {wins} |")
        lines += ["", "### 路由判定", "",
                  "替代方案须全部通过且无可靠性问题、用量完整、三题各自中位用时均胜、九次至少七次更快、"
                  "组中位用时至少减少 10%、中位 Token 不增加。C 还需以相同证据胜过 B。"
                  "下面列出各比较未满足的协议字段，详见 [逐条件判定](metrics.json)。", ""]
        for task, r in metrics["routes"].items():
            decisions = []
            for test, item in r["tests"].items():
                unmet = [k for k, ok in item["rules"].items() if not ok]
                decisions.append(test + " " + ("、".join(unmet) or "全部满足"))
            lines.append(f"- **{task} 选 {r['default']}**。{'。'.join(decisions)}。")
    if metrics["context"]:
        ctx = metrics["context"]
        lines += ["", "## 同题改变历史窗口", "", *usage_table(ctx["metrics"]), "",
                  f"对照使用 12 轮合成历史，裁剪组保留最近 8 条消息。{ctx['same_facts']}/{ctx['pairs']} 对结论及依据一致。"
                  f"实报总 Token 降幅为 {value(ctx['savings_pct'])}%。这组数据只涵盖三道范围追问。"]
    lines += ["", "## 异常与追踪", ""]
    for group, stats in grouped.items():
        batch = [r for r in rows if r["group"] == group]
        kinds = defaultdict(set)
        for r in batch:
            if not r["passed"]:
                kinds[r["cause"]].add(r["case"])
        issues = "，".join(k + " " + "、".join(sorted(v)) for k, v in sorted(kinds.items()))
        risks = Counter(risk for r in batch for risk in r["risk"])
        counts = "，".join(f"{k} {n}" for k, n in sorted(risks.items()))
        lines.append(f"- **{names[group]}**。{issues or '逐题通过'}。风险事件合计 {sum(risks.values())}"
                     + (f"（{counts}）" if counts else "") + "。")
        if group in {"live", "context"}:
            lines.append("  " + "。".join(
                f"{v} 有效报告 {g['ready_count']}/{g['trials']}，超时 {g['timed_out']}，"
                f"用量不全 {g['unknown_usage']}，跳过和未运行均为 0" for v, g in stats.items()) + "。")
    lines += ["", "风险分别统计错报成功、重复终态、错会话取消、越权、无依据因果断言、数值无法复核、重复执行和超额。"
              "每次未通过均可从失败索引追至观测行和运行 ID，执行前拒绝以观测 ID 追踪。", ""]
    return "\n".join(lines)


def files(directory):
    manifest, metrics, rows = summarize(directory)
    extras = ("countbot.json", "routes.jsonl", "confirmation/manifest.json",
              "versions/s6-to-first.patch", "versions/first-to-retest.patch", "versions/retest-to-routing.patch")
    manifest["evidence"] = {
        name: sha256((directory / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for name in extras if (directory / name).is_file()
    }
    if directory.name == "confirmation" and (directory.parent / "raw/retest.json").is_file():
        manifest["confirmation_of"] = json.loads((directory.parent / "raw/retest.json").read_bytes())["code"]["backend"]
    output = {
        "metrics.json": json.dumps(metrics, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "results.jsonl": "".join(encode(r) + "\n" for r in rows),
        "failures.jsonl": "".join(encode(r) + "\n" for r in rows if not r["passed"]),
        "summary.md": markdown(manifest, metrics, rows),
    }
    manifest["artifacts"] = {k: sha256(v.encode()).hexdigest() for k, v in output.items()}
    output["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return output


def render(directory, *, check):
    confirmation = directory / "confirmation"
    if (confirmation / "raw").is_dir():
        render(confirmation, check=check)
    output = files(directory)
    for name, content in output.items():
        destination = directory / name
        if check:
            if destination.read_text(encoding="utf8") != content:
                raise ValueError("复算不一致 " + name)
        else:
            destination.write_text(content, encoding="utf8", newline="\n")
    manifest = json.loads(output["manifest.json"])
    print("复算一致" if check else "已生成", manifest["cases"], "题", manifest["trials"], "次", directory)
