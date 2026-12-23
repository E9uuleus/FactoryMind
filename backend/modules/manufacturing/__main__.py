"""python -m backend.modules.manufacturing 仅运行本地合成样例。"""

import argparse
import asyncio

from loguru import logger

if __name__ == "__main__":
    logger.disable("backend")

from backend.modules.bacs.fixtures import FixtureReader, SAMPLE_SCOPE
from backend.modules.bacs.queries import ByDevice, Records
from backend.modules.tools.setup import FactoryToolRegistry

from .markdown import markdown
from .report import build_report


async def sample(case: str):
    reader = FixtureReader(fault=case if case in {"alarm-error", "alarm-timeout", "conflict"} else None)
    tools = FactoryToolRegistry.for_reader(reader)
    day = SAMPLE_SCOPE.date
    if case in {"zero", "no-data", "night", "all"}:
        shift, prefix = {"zero": (2, "DM-"), "no-data": (1, "ZZ-"), "night": (3, "DM-"), "all": (1, None)}[
            case
        ]
        return await build_report(tools, ByDevice(date=day, shiftId=shift, locationPrefix=prefix))
    return await build_report(
        tools,
        SAMPLE_SCOPE,
        previous=reader.calendar.get(day),
        trace=Records(locationId="DM-02", startDate=day, endDate=day),
    )


def main():
    parser = argparse.ArgumentParser(description="FM-001 离线可复算报告")
    parser.add_argument(
        "--case",
        default="normal",
        choices=("normal", "alarm-error", "alarm-timeout", "conflict", "zero", "no-data", "night", "all"),
    )
    parser.add_argument("--json", action="store_true", help="输出结构化证据、公式、图表数据和尝试事件")
    options = parser.parse_args()
    result = asyncio.run(sample(options.case))
    print(
        result.model_dump_json(indent=2) if options.json else markdown(result),
        end="\n" if options.json else "",
    )


if __name__ == "__main__":
    main()
