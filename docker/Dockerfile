# 严格隔离模式用的镜像（bench.py setup 在 isolation=docker 时自动构建）。镜像里没有任何测试相关的文件。
# 可复现性（审计 MT-F7）：
#   - DSH_VERSION 默认固定为 README 声明的离线验收版本 0.2.2-rc.5（不再用 latest）；CI docker-check 显式传入同一版本并核对实际安装版本；
#   - pip 直接依赖固定到已核实的 pytest 8.4.2 / openpyxl 3.1.5；
#   - 基础镜像默认仍用可漂移的 tag；离线环境无法取得可信 digest，可用 --build-arg NODE_IMAGE=node:24-bookworm-slim@sha256:<digest> 固定；
#     其余残留漂移（apt 包、npm 传递依赖、基础镜像）与升级办法见 docker/README.md。
ARG NODE_IMAGE=node:24-bookworm-slim
FROM ${NODE_IMAGE}
ARG DSH_VERSION=0.2.2-rc.5
ARG PYTEST_VERSION=8.4.2
ARG OPENPYXL_VERSION=3.1.5
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip3 install --no-cache-dir --break-system-packages "pytest==${PYTEST_VERSION}" "openpyxl==${OPENPYXL_VERSION}"
RUN npm i -g "@deepseek-ai/dsh@${DSH_VERSION}" && npm cache clean --force
# JS 题在断网容器里也能自己跑 jest：预装一份通用 jest/babel，工作目录里的 node_modules 链接指向这里
# 直接依赖写精确版本（docker/nodekit-package.json）；传递依赖残留见 docker/README.md
COPY nodekit-package.json /opt/nodekit/package.json
RUN cd /opt/nodekit && npm install --no-audit --no-fund && npm cache clean --force && chmod -R a+rX /opt/nodekit
RUN printf 'dsh=%s\npytest=%s\nopenpyxl=%s\njest=29.7.0\n' "${DSH_VERSION}" "${PYTEST_VERSION}" "${OPENPYXL_VERSION}" > /opt/dsh-bench-versions.txt
