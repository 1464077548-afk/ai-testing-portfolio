# tests/api · 接口测试层速查

> 完整设计（分层理由、用例规范、断言库、契约策略、CI 门禁、新增清单）见
> [`docs/api-test-design.md`](../../docs/api-test-design.md)。
> 本文只回答「东西在哪、怎么跑、加用例前先看什么」。

## 目录即分层

| 目录 | marker | 回答的问题 | 条数（2026-12-14） |
|---|---|---|---|
| `auth/` | `-m auth` | 凭据生命周期、401/403 分界、OAuth 状态机 | 27 |
| `functional/` | `-m functional` | 单资源 CRUD、字段、权限、列表行为 | 146 |
| `contract/` | `-m contract` | 官方 OpenAPI 两层校验、错误体/请求语义 | 30 |
| `reliability/` | `-m reliability` | 幂等、并发、分页完整性、状态机、边界 | 108 |
| `data/` | `-m data` | YAML 矩阵（`tests/data/api/*.yaml`，56 条） | 56 |
| `platform/` | `-m platform` | 版本、metadata、实例设置 | 4 |

合计 **30 个模块 / 228 个函数 / 371 条可执行用例**；数字由
`pytest tests/api --collect-only -q` 实数，不用手抄。

## 怎么跑

```bash
# 全部接口（需要 Token；根 .gitlab-ci.yml 的 regression:api 同款命令）
python -m pytest tests/api -q -n 4 --dist loadscope

# 按层
python -m pytest tests/api -m reliability -q
python -m pytest tests/api/auth -q

# 只读子集（无 Token 也能跑，prod 安全）
python -m pytest tests/api -m "not destructive" -q

# 契约 + 分页（冒烟 job 的第二段）
python -m pytest tests/api/contract/test_contract.py \
               tests/api/reliability/test_pagination.py -q -m "not destructive"
```

环境变量（`.env` 或 CI 变量）：`GITLAB_BASE_URL`、`GITLAB_TOKEN`、
`GITLAB_MEMBER_TOKEN`（第二个身份，越权断言必需）、`GITLAB_ROOT_PASSWORD`（OAuth/UI）。

## 写用例前先看

1. **分层**：这个问题属于哪一层？同一端点可以在多层出现，但断言目标不同。
2. **夹具**：`gl`（管理员）、`anon_client`（匿名）、`member_client`（第二身份）、
   `data_factory`（造数据并回收）、`a_project`、`an_open_issue`；
   鉴权/OAuth 夹具在 `conftest.py`。
3. **断言**：状态码/错误体/分页头/字段类型一律用 `gqa.api.assertions`，
   不要就地写 `assert resp.status < 500`。清单见设计文档第 6 节。
4. **规范门禁**：`pytest tests/unit/test_api_standards.py -q`。
   它检查目录、docstring、allure 四件套、marker、裸 `requests`、`sleep`、
   skip 原因、`requires_token`。红了按提示改，不要绕过。
5. **文档再生成**：改动用例后跑
   `python tools/export_case_inventory.py` 与 `python tools/export_api_doc.py`。

## 约定速记

- 命名 `test_<动作>_<预期>`；一个用例守一个行为；参数化只放同一规则的输入；
- 每条用例：module docstring（≥60 字）+ 用例 docstring + allure 四件套；
- 状态码精确断言；创建后回查；错误片段用服务端原话里的稳定部分；
- 数据由 `data_factory` 创建、登记、回收；不跨用例共享可变资源；
- 缺环境/凭据 → `skip` + 原因，绝不降级成 `pass`。

## 相关文件

- 断言库：`src/gqa/api/assertions.py`（自检：`tests/unit/test_api_assertions.py`）
- 数据工厂：`src/gqa/data/factory.py`
- 分页扫描器：`src/gqa/api/paging.py`
- 官方契约层：`src/gqa/contract/`、`docs/openapi.lock.json`
- 规范门禁：`tests/unit/test_api_standards.py`
- 设计文档：`docs/api-test-design.md`
