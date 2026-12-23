# 运行和复现 FactoryMind

[项目首页](README.md) · [在线交互回放](https://e9uuleus.github.io/FactoryMind/) · [架构](docs/architecture.md) · [样例数据](docs/data.md) · [评测口径](docs/results.md)

## Docker 运行

使用支持 Compose 的 Docker，在仓库根目录执行。首次构建需访问公开镜像、PyPI 和 npm，运行时无需联网。

```sh
docker compose up --build -d --wait
docker compose ps
```

访问 [工作台](http://127.0.0.1:8000/) 和 [就绪检查](http://127.0.0.1:8000/readyz)。端口占用时，把 [示例配置](.env.example) 复制到新文件 `.env`，修改 `FACTORYMIND_PORT` 后重启。端口仅绑定本机，浏览器与服务同源。请使用新版 Chrome 或 Edge。

```sh
docker compose --profile test build test
docker compose --profile test run --rm test python -m pytest -q
docker compose --profile test run --rm test python -m evals.run --mode check
docker compose --profile test run --rm test python -m evals.run --mode replay
docker compose down
```

测试镜像不连接外部网络。演示镜像使用内存数据库，不挂载宿主目录。刷新页面可找回同一访客的会话，停止并重建容器后清空。再次执行启动命令即可从相同合成样例开始。测试镜像随容器销毁产生的临时结果也会清除，保留评分文件请使用下面的开发命令。

## 本机开发

使用 Python 3.12、Node.js 24。建议在全新虚拟环境中执行。Windows 先用 `py -3.12 -m venv .venv` 和 `.\.venv\Scripts\Activate.ps1`，Linux 或 macOS 用 `python3.12 -m venv .venv` 和 `source .venv/bin/activate`。

```sh
python -m pip install --require-hashes -r requirements/dev.lock
npm --prefix frontend ci
npm --prefix frontend run build:check
python start_app.py --mode demo --port 8000
```

只运行已构建的前端和 Python 工作台时，可以安装 `requirements/demo.lock`。开发启动默认采用 A，容器显式使用 `FACTORYMIND_VARIANT=auto`。在 PowerShell 用 `$env:FACTORYMIND_VARIANT = 'auto'` 可启用同一路由。源代码模式使用当前用户的专用 SQLite 数据库。把 `FACTORYMIND_DEMO_DB` 设为 `:memory:` 可随进程清空。请勿把它指向其他项目的数据库。

## 验证

在第二个终端激活同一环境。浏览器测试首次需在 `frontend` 目录执行 `npx playwright install chromium`，Linux 缺少系统库时可按 Playwright 提示安装。用例会自行运行隔离的测试服务。

```sh
python -m pytest tests -q
python -m contracts.s2.verify
python -m contracts.s3.shutdown
python -m contracts.s4.verify
python -m contracts.s5.verify
python -m contracts.s6.verify
python -m contracts.s6.mcp_check
python -m contracts.s7.verify_routes
python -m scripts.verify_history
python -m evals.run --mode check
python -m evals.run --mode replay --out temp/replay
python -m scripts.validate_release temp/replay
npm --prefix frontend test
npm --prefix frontend run test:e2e
```

每次采集用新的输出目录。`--mode check` 核对仓库内的回放，`scripts.verify_history` 从历史原始记录复算实验，`scripts.validate_release` 要求新采集的 50 × 3 个结果逐一通过。冻结题目、评分器和历史模型版本都可在 [协议](contracts/s7/protocol.json) 中定位。

## 构建静态回放

```sh
python -m scripts.record_pages
npm --prefix frontend run build:pages
npm --prefix frontend run test:pages
npm --prefix frontend run preview -- --outDir pages --host 127.0.0.1
```

最后一条命令输出本地预览地址。回放数据由一次性内存会话生成，去除会话、运行与跟踪标识。浏览器仅加载静态文件，播放进度保存在当前标签页。演示不接受任意问题。源站使用[发布工作流](.github/workflows/tests.yml)，只允许指定仓库主分支通过检查后部署。派生仓库默认仅运行验证。

## 依赖与范围

Python 的三个 `requirements*.txt` 列出直接依赖并沿用 S7 指纹，两个 `requirements/*.lock` 固定对应环境的完整依赖和文件摘要。前端使用 `npm ci` 按 `frontend/package-lock.json` 安装。六个生产查询工具仅用于演示读数。上游尚保留的命令、外部消息、配置与通用知识库代码由原测试覆盖，演示入口不注册这些工具或路由。
