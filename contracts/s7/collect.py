"""采集与评分分离。只接收白名单输入，原始记录先写入独立压缩包，不覆盖已有记录。"""

from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import datetime, timezone
import gzip
from hashlib import sha256
from importlib.metadata import version
import os
import platform
from unittest.mock import patch
from uuid import uuid4

from backend.modules.manufacturing.chat import _analyst
from backend.modules.manufacturing.single_agent import LIMITS
from .execute import evaluate
from .protocol import BASE, LIVE, PINNED, PROTOCOL, cases, encode, schedule, sources


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def file_hash(path):
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def check_inputs(live, model, engine):
    for k in ("max_model_requests", "max_tool_attempts", "max_tokens", "timeout_seconds", "tool_timeout_seconds"):
        if getattr(LIMITS, k) != PROTOCOL["per_run"][k]:
            raise ValueError("预算与协议不符 " + k)
    if live and (not model or not engine or os.getenv("FACTORYMIND_MODEL_NAME") != LIVE["model"]
                 or file_hash(model) != LIVE["weight_sha256"] or file_hash(engine) != LIVE["server_zip_sha256"]):
        raise ValueError("需提供协议指定的本机模型别名、GGUF 和服务程序原始压缩包")


async def collect(group, out, *, model=None, engine=None):
    table = cases()
    live = group in {"live", "context"}
    check_inputs(live, model, engine)
    entries = list(schedule(group, table))
    data = out / "raw"
    data.mkdir(parents=True, exist_ok=True)
    target, meta = data / (group + ".jsonl.gz"), data / (group + ".json")
    if meta.exists() or target.exists():
        raise FileExistsError("保留已有原始记录，请改用新输出目录")
    config = dict(group=group, count=len(entries), start_utc=utc(), upstream=BASE, inputs=PINNED, code=sources(),
                  mode="live" if live else "replay", model=LIVE["model"] if live else "FM-001-A.1",
                  python=platform.python_version(), platform=platform.system() + "-" + platform.machine(),
                  packages={name: version(name) for name in ("httpx", "fastapi", "pydantic", "sqlalchemy")})
    # 一个相同题目的轮次共用默认模型额度。每个被测运行另有固定的 8 次请求上限。
    previous = None
    with gzip.open(target, "xt", encoding="utf-8", newline="\n", compresslevel=6) as stream:
        async with AsyncExitStack() as stack:
            for index, (key, variant, repeat, window) in enumerate(entries, 1):
                if previous != (key, repeat):
                    await stack.aclose()
                    with patch.dict(os.environ, FACTORYMIND_MODEL_MODE=config["mode"], FACTORYMIND_VARIANT="A"):
                        agent = await _analyst(stack)
                    previous = key, repeat
                sample = {k: table[key][k] for k in ("id", "question", "history")}
                record = dict(case=key, variant=variant, repeat=repeat, window=window, utc=utc(),
                              observation_id=uuid4().hex)
                row = await evaluate(sample, replace(agent, variant=variant), table["PR-01"]["question"],
                                     window=window, protocol=LIVE)
                stream.write(encode(dict(record, observation=row)) + "\n")
                stream.flush()
                print(group, index, len(entries), key, variant, repeat, window or "-", row["state"], flush=True)
    if sources() != config["code"]:
        raise RuntimeError("采集过程中源文件发生变化，本批次未封存")
    config.update(end_utc=utc(), sha256=file_hash(target))
    with meta.open("x", encoding="utf8", newline="\n") as f:
        f.write(encode(config) + "\n")
