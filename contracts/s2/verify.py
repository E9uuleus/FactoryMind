"""核对公开的合成契约。"""

import asyncio
import json
from pathlib import Path

from backend.modules.bacs.fixtures import DEMO_ACCESS, FixtureReader
from backend.modules.bacs.queries import QUERIES
from backend.modules.bacs.readers import BaCSReadPort


CASES = json.loads(Path(__file__).with_name("expectations.json").read_bytes())["cases"]
TYPES = {q.tool: q for q in QUERIES}


async def check_contract(reader: BaCSReadPort, case: dict) -> dict:
    query = TYPES[case["tool"]].model_validate(case["params"])
    reply = await reader.read(query)
    if reply.coverage != "complete":
        raise AssertionError(f"{query.tool} 覆盖不完整")
    data = reply.data.model_dump()
    for path, expected in case["expected"].items():
        value = data
        for key in path.split("."):
            value = value[int(key)] if key.isdigit() else value[key]
        if value != expected or isinstance(value, bool) != isinstance(expected, bool):
            raise AssertionError(f"{query.tool} 字段不符 {path}")
    return data


async def verify():
    fixture = FixtureReader()
    for case in CASES:
        await check_contract(fixture, case)
    print(f"{len(CASES)} 组通过 · FixtureReader")


if __name__ == "__main__":
    asyncio.run(verify())
