# 社区车队车圈校正工位排程

梭湾社区车队四席自修车坊的纯后端工作流。进站时记录车圈横摆、跳动和张力离散度。旧工位表统一预留半小时，深圈换夹具时常超时，夹死的调辐帽又会拉高后续工单的平均估时。交给工位管理员一份按交车倒计时排序的台架分派和保守时长，单列超出历史测量范围的工单。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18293/healthz
curl --fail http://127.0.0.1:18293/api/workflow
```

直接访问 API 使用端口 19293，通过网关使用 18293，PostgreSQL 映射至 17793。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `suowan-wheel-bench-W6.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-bicycle-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/wheel-truing-tickets` 定位 `suowan-wheel-bench-W6.csv`。自有批次通过 `POST /api/wheel-truing-tickets` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 多元 Theil–Sen 稳健回归 指标 `holdout_bench_mae_min`。门槛为 ≤ 8，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18293/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-bicycle-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/wheel-bench-reservations?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

### 校正台架排程

分析员在开门前用 `suowan-wheel-bench-W6.csv` 汇总已完工车圈工时和候排工单。横摆、跳动以毫米记录，张力变异记录为百分比，深圈由入站员标记。候排工单的 `observed=0`，工时填零。少于 30 个正工时完工样本、用于拟合的测量中不足两项有变化或者候排工时非零时，作业返回相应的输入错误。

Theil–Sen 在训练集标准化测量后，从至多 1,500 个确定性子样本拟合线性回归，取系数空间中位数。冻结 25% 的完工记录评估平均绝对误差。全部完工数据用于候排估时。台架预留按留出组有符号残差（实绩减估计）的设定分位数加上工时余量，再按 5 分钟向上取整。测量落在训练范围外的工单移交实测，并保留它的估时供对照。

审批发布后，工位管理员输入可预约的车圈件数 `capacity`，按交车倒计时、预留分钟数、工单 ID 依次切分候排工单，返回每种台架的预约量、累计台架分钟、溢出数量和进站复测编号。默认演示包含 150 个实绩和 30 个候排工单，候排横摆大于既有范围的两项应进复测清单。用 `capacity=0` 检查清单为空且保留复测编号。

## 换横摆表后的补时券

更换横摆表后，新表读数必须先换算回旧表刻度，原 Theil–Sen 估时模型才能继续使用。补时券接口位于 `/api/gauge-vouchers`，按下列规则闭环：

1. 分析员用 `POST /gauge-vouchers/calibrations` 建立一次换表校准期，再用 `.../readings` 录入**同一车圈**的新旧双表读数，每条记录标注班次 `shift_id`。
2. 换算采用同圈双表读数的一元线性拟合（`old = slope * new + intercept`）。重算时对每个班次做一次**留一班**折：剔除该班次后拟合，再用该折换算换表后的全部工单，并复用原模型（旧表实绩重训、同样的 25% 留出与 85% 分位余量、5 分钟向上取整）重估预留。
3. 每套换算把各队**全班次**工单的超时 `实绩 − 重估预留` 相加；每队最终补券分钟取各折合计的**最低值并向下取整**，负数按 0 处理。
4. 校表记录**晚到补录**一旦入账，凡在该校准期有换表后工单的车队立即暂停领券（HTTP 423）；只有触发一次最新重算、新周期落账后才恢复领取。
5. 已领取的券始终有效；重算下调权威额度时，多发部分记为 over-issue，从该队以后新增的补券额度中优先抵扣，不会倒扣已发券。
6. 补录与领券的先后以 `voucher_journal` 的自增序号为准；行锁保证同队并发领取串行化。
7. 领取必须带 `Idempotency-Key`，幂等域为「车队 + 请求键」。重试返回原始券及其入账依据快照（`basis`），绝不重复发券。

典型顺序（分析员令牌）：

```bash
# 1. 建立校准期
curl -s -X POST http://127.0.0.1:18293/api/gauge-vouchers/calibrations \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"gauge_code":"yaw-X2","installed_at":"2026-11-20T00:00:00Z"}'
# 2. 录入旧表实绩工单与换表后工单（批量）
#    POST /gauge-vouchers/completed-tickets
#    POST /gauge-vouchers/calibrations/{id}/post-repair-tickets
# 3. 录入至少两个班次的同圈双表读数
#    POST /gauge-vouchers/calibrations/{id}/readings
# 4. 重算并落账补券周期
curl -s -X POST http://127.0.0.1:18293/api/gauge-vouchers/calibrations/{id}/recompute \
  -H "Authorization: Bearer $TOKEN"
# 5. 车队领取（带幂等键）
curl -s -X POST http://127.0.0.1:18293/api/gauge-vouchers/fleets/fleet-1/claims \
  -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: claim-2026-11-21-01'
# 6. 查看各队暂停状态与可领余额
curl -s http://127.0.0.1:18293/api/gauge-vouchers/fleets -H "Authorization: Bearer $TOKEN"
```

领域规则（换算拟合、留一班、最低折取整、台账抵扣、暂停与幂等）由 `backend/tests/` 下的 36 项无状态测试覆盖；真实 SQL、行锁与 journal 顺序由 `tests/integration/` 在有 PostgreSQL 时执行。

```bash
# 无外部服务时：领域 + 服务 + HTTP 契约（集成测试自动跳过）
cd backend && python3 -m pytest -q
# 容器内全量（含 PostgreSQL 集成测试）
docker compose --profile test run --rm tests
```

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `lateral_mm` | 0–12 |
| `radial_mm` | 0–12 |
| `tension_cv_pct` | 0–100 |
| `deep_rim` | 0–1 |
| `due_hours` | 0–96 |
| `bench_minutes` | 0–180 |
| `observed` | 0–1 |

调优字段为 `prediction_quantile`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。`calibration.py` 负责同圈双表拟合与留一班折，`recompute.py` 复用原模型重估预留并按最低折汇总超时，`ledger.py` 是补时券台账的纯函数规则。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。补时券的事务编排在 `services/vouchers.py`，SQL 仓储在 `models/vouchers.py`。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。`002_vouchers.sql` 定义校准期、双表读数、新旧工单、补券周期、车队台账、入账 journal 与幂等领取。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
