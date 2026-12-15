# CI/CD 设计：一条流水线，四种决策

> 目标不是"让流水线变绿"，而是让每一盏灯都能回答一个具体问题：
> 这次提交能不能合？合进去之后主干还活着吗？系统有没有变慢、变脆、变危险？

## 1. 为什么流水线在仓库根

两个平台都**只读仓库根**的流水线配置：GitLab 读 `.gitlab-ci.yml`，GitHub Actions 读
`.github/workflows/*.yml`。这是 monorepo —— 子工程只是目录，不是独立仓库，
把配置写进子目录 = 永远不会被触发（踩过的真坑：workflow 放在 `gitlab-qa/.github/workflows/`，
仓库里看着有 CI，GitHub 侧 `actions/runs` 却始终是 0）。

因此根目录统一放四份配置：

| 文件 | 平台 | 覆盖 |
|---|---|---|
| `.gitlab-ci.yml` | GitLab CE（自建） | 整仓编排：unit / smoke / 回归 / 性能 / 安全 / 报告 |
| `.github/workflows/ci.yml` | GitHub Actions | `gitlab-qa` 主工程，`defaults.run.working-directory: gitlab-qa` |
| `.github/workflows/api-lab.yml` | GitHub Actions | `api-lab` 练手工程（PR + 夜间） |
| `.github/workflows/rag-eval.yml` | GitHub Actions | `rag-eval` RAG 评测工程 |

GitHub 侧 `defaults.run.working-directory` 让所有 `run` 步骤进入子工程；
但 `uses:` 步骤（如 upload-artifact）不吃这个设置，路径必须显式带子工程前缀（如 `gitlab-qa/allure-results`）。
子工程里保留的 `.gitlab-ci.yml` 仅作"拆成独立仓库时"的参考，不会被执行。

GitHub `api` job 会临时起一个 GitLab CE。**镜像必须按 digest 钉死到契约锁对应的
19.0.1**：用 `latest` 时 CI 在 2026-12 拉到的是 19.6.3，而契约锁是 19.0.1，
字段和参数校验都变了（例如 milestones 开始拒绝 `sort=desc`），整批用例假红。
镜像起好后会再核对 `/version`，版本不一致直接失败，不再只写一句 warning。

**就绪探针不能用 `/-/health`**：GitLab 19 上该端点已下线，返回 404
（本机 19.0.1 与 CI 都实测），拿它判就绪会让已经启动好的实例白等 10 分钟后超时。
现在用 `/users/sign_in` 返回 200 作为 Rails 就绪信号，并在循环里检查容器是否提前退出，
退出则立刻打印 `docker logs` 失败，不再空耗整个超时窗口。

契约基准按三层哈希锁：官方原文 `openapi-upstream.json`、人工评审补丁
`openapi-patches.json`、生成的运行时 `gitlab-openapi.json`。
`tools/contract_lock.py --verify` 会从原文重新应用补丁并要求与运行时契约逐字节一致，
所以改补丁必须走 `--fetch` 重建锁；只改运行时 JSON 会被 CI 拦下。

## 2. 四档触发源

| 触发源 | 什么时候 | 跑什么 | 回答什么问题 | 耗时量级 |
|---|---|---|---|---|
| `push`（每次提交） | 开发推分支 / 合入主干 | `unit` `quarantine` `smoke` | 框架没坏？环境活着？ | 1–2 min |
| `merge_request_event` | 开 MR / MR 有新提交 | 上面全部 + `regression:api` `regression:ui` `regression:e2e` | 合进去会不会弄坏主干？ | 6–10 min |
| `schedule`（夜间 02:00） | 每天 | 全量 + `perf` `security` `flake` | 系统有没有退化、变慢、变脆？ | 10–15 min |
| `web`（手动） | 人点按钮 | 全量；`perf` / `security` 默认 manual | 发布前复测 | 按需 |

**性能与安全刻意不进 PR**：CI 机器上的性能数据没有可比性，安全用例会写数据且需要人判读。
把它们放进门禁，唯一的结果是所有人学会无视红灯。

## 3. 门禁怎么真正"挡住"合并

三层，缺一不可：

1. **保护分支**：`main` 受保护（push 仅 Maintainer、merge 仅 Maintainer，
   禁止 force push）。日常改动走 MR；保护分支的价值是挡住误推与强推，
   **不是**门禁本身 —— GitLab CE 的 API 不接受"push 权限 = No one"
   （实测 `allowed_to_push: [{access_level: 0}]` 会被忽略、落回 Maintainers），
   这一点如实记录，不假装有更严的限制。
2. **Pipelines must succeed**：项目设置 `only_allow_merge_if_pipeline_succeeds`。
   MR 的头流水线没绿，Merge 按钮就是灰的；用 API 直接 merge 会返回 405。
   这是免费版真正的硬门禁。
3. **MR 流水线包含回归**：`regression:api` / `regression:ui` / `regression:e2e` 三个 job
   只在 MR 与主干上出现。UI 与 E2E 拆成独立 job —— 失败时能一眼定位到层，
   且不会因为其中一个崩了把另一层的证据一起丢掉。

> 注：GitLab CE（Free）不提供审批规则（Approval Rules，那是 Premium 功能）。
> 免费版能做的"人审"是 **Pipelines must succeed + 保护分支**，
> 这里如实使用免费版能力，不假装有审批流。

## 4. Job 一览

| Job | stage | 规则 | 产物 |
|---|---|---|---|
| `unit` | check | 所有流水线 | allure-results |
| `quarantine` | check | 所有流水线 | —（隔离区体检，缺原因/缺期限/已到期即红） |
| `smoke` | smoke | 所有流水线 | allure-results |
| `regression:api` | regression | MR / 主干 / 夜间 / 手动 | allure-results（`-n 4` 并行） |
| `regression:ui` | regression | MR / 主干 / 夜间 / 手动 | allure-results + 截图/trace |
| `regression:e2e` | regression | MR / 主干 / 夜间 / 手动 | allure-results |
| `perf` | perf | 夜间 / 手动 | allure-results（P95/错误率/抖动/吞吐门禁） |
| `security` | security | 夜间 / 手动 | allure-results（先 `ensure_member`，缺第二身份直接红） |
| `flake` | security | 夜间 | `artifacts/flake/`、`flake-report.json` |
| `report` | report | 所有流水线 | 合并后的 Allure HTML（`public/`） |

## 5. 需要的 CI/CD 变量

全部在 *Settings → CI/CD → Variables*，除 `TARGET_URL` 外均 Masked：

| 变量 | 作用 |
|---|---|
| `TARGET_URL` | 被测实例地址。runner 与被测实例同在 compose 网络时用 `http://gitlab-ce:8929` |
| `GITLAB_TOKEN` | 管理员 PAT：写操作、构造数据、越权断言的主身份 |
| `GITLAB_MEMBER_TOKEN` | 第二身份 PAT。**缺它越权断言会退化成假绿**，所以安全 job 先跑 `ensure_member.py` |
| `GITLAB_ROOT_PASSWORD` | UI 用例构造登录态 |
| `SECURITY_ALLOWED_HOSTS` | 安全用例的显式授权目标（信任边界守卫） |
| `PERF_*` | 性能阈值：并发、样本数、P95、环境基线预算 |

## 6. 运行器（runner）怎么接

被测实例和 runner 都在 Docker 里，关键是**名字要能互相解析**：

```bash
# runner 与被测实例同一个 compose 网络，注册时用容器名而不是 localhost
docker network create gitlab-ce_default   # 已由 docker compose 创建
docker run -d --name ai-portfolio-runner --restart unless-stopped \
  --network gitlab-ce_default \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v ai-runner-config:/etc/gitlab-runner \
  gitlab/gitlab-runner:latest

docker exec ai-portfolio-runner gitlab-runner register --non-interactive \
  --url http://gitlab-ce:8929 \
  --clone-url http://gitlab-ce:8929 \
  --token "$RUNNER_TOKEN" \
  --executor docker \
  --docker-image python:3.13-slim \
  --docker-network-mode gitlab-ce_default
```

两个坑：

- `--url` 写成 `localhost:8929` 时，**job 容器里的 localhost 是它自己**，clone 必然失败。
  容器里必须用服务名 `gitlab-ce`（或 `host.docker.internal`）。
- `--clone-url` 要和 `--url` 一致，否则 API 能连上、代码拉不下来。

## 7. 本地复现（不经过 CI）

```bash
cd gitlab-qa
python -m pytest tests/unit -q                       # 框架自检
python -m pytest tests/smoke tests/api/contract/test_contract.py -q -m "not destructive"
python -m pytest tests/api -q -n 4 --dist loadscope  # 接口全量
python -m pytest tests/ui tests/e2e -q               # UI / 端到端
python -m pytest tests/perf -q                       # 性能（有阈值）
python -m pytest tests/security -q                   # 安全（白名单内）
python tools/flake.py --check-quarantine --verify-nodeids
```
