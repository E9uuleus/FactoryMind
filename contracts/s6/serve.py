"""浏览器验收使用独立进程与内存数据库，不读取本机工作台、Core 或模型配置。"""

import argparse
import os

import uvicorn


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18760)
    args = parser.parse_args()
    os.environ.update(FACTORYMIND_MODE="demo", FACTORYMIND_VARIANT="A", FACTORYMIND_MODEL_MODE="replay",
                      FACTORYMIND_DEMO_DB=":memory:")
    uvicorn.run("backend.app:app", host="127.0.0.1", port=args.port, http="h11",
                proxy_headers=False, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
