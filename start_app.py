"""从本机启动 FactoryMind。默认在 FM-001 上运行单 Agent 回放。"""

import argparse
import os

import uvicorn


def main(*, reload: bool = False) -> None:
    parser = argparse.ArgumentParser(description="FactoryMind 合成数据服务")
    parser.add_argument("--mode", choices=("demo", "integration"), default=os.getenv("FACTORYMIND_MODE", "demo"))
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1～65535 之间")
    os.environ["FACTORYMIND_MODE"] = args.mode
    # Java HttpClient 默认尝试 h2c。h11 拒绝升级后仍能按 HTTP/1.1 完整读取 JSON 请求体。
    uvicorn.run(
        "backend.app:app", host="127.0.0.1", port=args.port, reload=reload,
        http="h11", proxy_headers=False,
    )


if __name__ == "__main__":
    main()
