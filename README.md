> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 农贸移动摊位冷柜分时推荐

农贸市场值班员提交移动摊位共享冷柜取用档期，服务返回满足温区和周转时限的冷柜组合。每条建议带有效版本、检索来源和观测状态。消毒时段禁用，独立托盘数保留给请求摊位。

## 本地运行

```sh
export PYTHONPATH=src
python3 -m stallchill demo
python3 -m stallchill demo --dirty
python3 -m unittest
pytest -q
```

`demo --dirty` 使用独立的临时库，先查询登记册，再签发含错误行的增量、变更限制与观测值，最后展示变化前后的结果与拒绝原因。

## 查询与发布

```sh
python3 -m stallchill seed
python3 -m stallchill chill '摊位冷柜' --request-id local-example
python3 -m stallchill versions
python3 -m stallchill serve --seed
```

`--input` 可以读取由 `working_register.json` 的 `query` 对象另存的请求。`load` 接收登记、签发、恢复、词典、限制和观测 JSON。

## 早市档期签发与占盘

在查询里带上单号与收货时限，推荐入口就会在分时推荐之上完成档期裁决并原子占盘：

```sh
cat > /tmp/order.json <<'JSON'
{"request_id":"order-001","order_id":"ORDER-001","subject":"morning-stall",
 "text":"摊位冷柜","category":"乳品冷区","amount":1,"receive_deadline":1780001200}
JSON
PYTHONPATH=src python3 -m stallchill chill --input /tmp/order.json
```

回执的 `slot_booking.decisions[].start_at` 与 `locker_rotation[].start_at` 就是启柜时刻；`GET /api/chill/receipt?request_id=order-001` 回读可见。同一 `order_id`（即使换新 `request_id`）重试沿用原档期、不重复扣盘；同 `request_id` 的完全相同重试返回同一回执。

交还反馈（同一 `action_id` 可安全重试，重试不延长消毒等待）：

```sh
python3 -m stallchill feedback /tmp/return.json   # {"request_id":"order-001","action_id":"ret-1","kind":"return","item_id":"chill-west"}
python3 -m stallchill order ORDER-001
```

消毒未结束的柜子只有在 `sanitation_end <= receive_deadline` 时才允许提前占盘（裁决为 `early_sanitation`，启柜时刻仍为消毒结束时刻）；盘位被已确认未交还的托盘占满或启柜晚于收货时限时，该档期进入 `slot_booking.rejected` 并给出 `tray_capacity_occupied` / `sanitation_after_receive_deadline` 原因。HTTP 另有 `POST /api/chill/order`、`GET /api/chill/order?order_id=…`、`POST /api/chill/return`。字段与状态约定见 [接口与运行数据](docs/SPEC.md)。

## Compose

```sh
docker compose up --build -d
curl -fsS http://127.0.0.1:18207/healthz
curl -fsS http://127.0.0.1:18207/routes
docker compose exec app python3 -m stallchill demo --dirty
docker compose exec app python3 -m unittest
docker compose down
```

使用 `POST /api/chill` 提交查询，`GET /api/chill/receipt?request_id=…` 回读判断，`POST /api/chill/feedback` 记反馈。变更接口需要 `SEARCH_OPERATOR_KEY`。通过 `SEARCH_READER_KEYS` 配置可读取授权条目的身份。两项均由环境注入。查询与管理的字段字典见 [接口与运行数据](docs/SPEC.md)。
