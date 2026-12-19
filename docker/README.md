# Docker 隔离镜像的版本与可复现性（审计 MT-F7）

[docker/Dockerfile](Dockerfile) 用于 `isolation: docker` 的作答容器；CI 的 `docker-check` job 会构建它并在断网容器里核对实际安装版本。

## 已固定/已验证的版本

| 组件 | 固定位置 | 值 | 校验 |
|---|---|---|---|
| DSH CLI（npm 全局） | `ARG DSH_VERSION` 默认值；`ci.yml` 的 `docker-check` 显式 `--build-arg DSH_VERSION=...` | `0.2.2-rc.5`（与 README 第 2 节声明的离线验收版本一致） | 容器内读取 `@deepseek-ai/dsh/package.json` 版本并断言相等；`dsh --version` 冒烟 |
| pytest | `ARG PYTEST_VERSION` / `pytest==` | `8.4.2` | 容器内 `import pytest` 断言 `__version__` |
| openpyxl | `ARG OPENPYXL_VERSION` / `openpyxl==` | `3.1.5` | 容器内 `import openpyxl` 断言 `__version__` |
| Jest（nodekit 直接依赖） | `docker/nodekit-package.json` 精确版本 | `jest` / `babel-jest` 29.7.0、`@babel/core` 7.25.2、`@babel/preset-env` 7.25.4、`core-js` 3.37.1 | 容器内读取 `/opt/nodekit/node_modules/jest/package.json` 版本并断言 |
| pytest/openpyxl（本机 pip） | 根 `requirements.txt` 区间上界 | `openpyxl>=3.1,<3.2`、`pytest>=7,<9` 等 | `tests/test_audit_remediation_meta.py` 静态检查每条依赖都有上界/精确版本 |

镜像内还会写一份 `/opt/dsh-bench-versions.txt`，记录构建时使用的 dsh/pytest/openpyxl/jest 版本。

## 仍存在的漂移风险（如实说明）

- **基础镜像 tag 未固定 digest**：`NODE_IMAGE` 默认仍是 `node:24-bookworm-slim` 这个可变 tag（离线构建环境无法取得可信的 `sha256` 摘要，贸然写死未知摘要会让构建直接失败）。需要逐字节复现时请传 `--build-arg NODE_IMAGE=node:24-bookworm-slim@sha256:<digest>`；`docker-check` 会打印构建出的镜像 `RepoDigests`/`Id` 作为追踪记录。
- **apt 包未固定版本**：`python3`、`python3-pip`、`git`、`ca-certificates` 随 Debian 基础镜像版本变化；固定基础镜像 digest 可一并冻结。
- **npm 传递依赖未锁定**：`docker/nodekit-package.json` 的五个直接依赖已从 `^`/`~` 改为精确版本，但 `npm install` 解析出的传递依赖仍可能随时间漂移。彻底固定需要在有网络的维护环境生成并提交 `package-lock.json`，并改用 `npm ci`；当前离线审计环境无法生成可信 lockfile，故未伪造。
- **DSH 新版本升级**：先在有网络环境验证 `@deepseek-ai/dsh@<新版本>` 可安装并跑通 `dsh --version` 与现有用例，再同时更新 README 验收版本、`docker/Dockerfile` 的 `ARG DSH_VERSION`、`.github/workflows/ci.yml` 的 `docker-check` 构建参数与本表；`tests/test_audit_remediation_meta.py` 会检查三处一致。
- **包根发布 zip 的跨 zlib 稳定性**：`tools/pack_package.py` 固定时间戳 1980-01-01 与压缩级别 6，同一机器两次打包逐字节一致（CI 实际打包两次 `cmp` 校验）；不同 zlib 版本的压缩字节不保证相同，发布以 `SHA256SUMS.txt` 为准。
