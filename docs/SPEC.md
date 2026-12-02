# 农贸移动摊位冷柜分时推荐接口约定

## 查询

请求使用 JSON 对象。`request_id` 在同一读者下唯一，完全相同的重试读取已签发回执。`subject` 关联同一次业务，`text` 是原始查询。`district`、`category` 可限制地区与温度分区，`tray_count` 描述请求规格。`amount` 与 `limit` 为正整数。`from_request` 关联本读者同一业务的前序回执。

`at` 是 UTC Unix 秒，可省略。目录、词典和观测取当时版本。历史请求仍需通过现在的授权和禁令。目录条目、关闭令和有效期均使用 `[opens, closes)`。

## 目录与限制

一个目录条目由 `identifier`、`title`、`detail`、`source`、`district`、`category`、`tags`、`audience`、`opens`、`closes`、`capacity`、`tray_count`、`quality`、`fallback`、`flags` 和 `partner` 给出。`sequence` 为来源端单调游标，`upsert` 替换条目，`withdraw` 保留游标并移出当前目录。`fallback` 的单位为 min，在没有可用观测时使用。消毒时段禁用，独立托盘数保留给请求摊位。

`POST /api/admin/stage` 使用 `draft, expected_generation, changes` 准备增量，`publish` 使用 `draft, effective_at` 签发，`restore` 使用 `target_generation, expected_generation, effective_at` 恢复旧内容并保留当前游标。相同编号和版本的相同操作可重试，提交到旧世代会得到 409。`restrictions` 用 `rules` 全量替换现行限制，包含 `kind, selector, subject, opens, closes, reason`。授权的 `subject` 为 `principal:role`，角色须出现在条目 `audience`。

## 检索与在线特征

主通道采用稀有词覆盖，只统计可见且通过准入的目录。第二候选来源为 `phrase_chain`。系统以 `weight / (rrf_floor + rank)` 合并两个通道，原始分数不跨通道直接比较。名次和平分按标识稳定打破。

`observations` 用 `rows` 追加 `turnaround`，包含 `identifier, field, sampled, received, schema, unit, value, origin`。`lexicon` 用 `entries` 提交 `source, target, priority, scope`。两者均带 `expected_generation` 与 `effective_at`。第 2 版使用 min，第 1 版的 s 按 `legacy_factor` 转换。采样与交付两时刻都不晚于查询时才可用，并受 `feature_ttl` 约束。选择最近截面中的保守分位点，不将单个延迟事件重复计入。

## 签发与反馈

`locker_rotation` 是最终列表，`selection` 是给农贸市场值班员的业务摘要。`rejected` 给出过滤原因汇总，未授权条目不参与候选统计。`binding` 记录目录、词典、限制和观测版本。上游换版后旧回执返回 `edition_changed`，客户端以新请求编号重新查询。反馈字段为 `request_id, action_id, kind, item_id, note`，同一 `action_id` 可安全重试。

## 冷柜档期签发与托盘占盘

推荐入口 `POST /api/chill` 在原查询字段之外接受档期上下文（全部可选，出现任一字段即进入签发裁决）：

- `order_id`：单号，别名 `order_no`、`order_number`、`order_code`、`ticket_id`、`ticket_no`、`bill_no`、`bill_id`；缺省取 `request_id`。同一读者下同一单号即使携带新的 `request_id` 重试，也原样返回首次回执、沿用原档期，不重复扣盘；同单号携带不同业务参数返回 `order_conflict`（409）。同一 `request_id` 的完全相同重试仍走回执缓存。
- `receive_deadline`：收货时限（UTC Unix 秒），别名 `deadline`、`receive_by`、`delivery_deadline`、`arrival_deadline`、`latest_receive_at`、`receive_at` 等。
- `slot_at`：期望档期开始/启柜时刻（UTC Unix 秒），别名 `scheduled_at`、`appointment_at`、`start_at` 等；缺省为请求时刻。
- 开关字段 `book`、`reserve`、`pre_reserve`、`issue_slot` 等（布尔）。

裁决在推荐组合选出后、同一写事务内完成（`BEGIN IMMEDIATE`，并发接单串行化）：

1. 每柜已确认未交还的占用为 `slot_holds` 中 `state='confirmed'` 的 `tray_sets` 之和；交还后状态转 `returned` 并释放托盘。可用盘位 = 目录 `capacity` − 已确认占用。
2. 消毒锚点取该柜最近一次交还记录 `cabinet_returns`：消毒结束时刻 = 第一次交还时刻 + 消毒时长。时长取目录条目的 `sanitation_seconds`（或 `sanitation_minutes`），缺省取策略 `sanitation_seconds`/`sanitation_minutes`（内置 300 秒）。
3. 最早启柜时刻 `start_at = max(slot_at 或当前时刻, 消毒结束时刻)`；消毒未完成时该档期标记 `early_reserved=true`、`adjudication='early_sanitation'`，即"提前占盘"，但启柜时刻仍是消毒结束时刻。
4. `请求盘数 > 可用盘位` 时该档期拒绝，原因 `tray_capacity_occupied`；`start_at > receive_deadline` 时拒绝，消毒导致的记 `sanitation_after_receive_deadline`，否则 `slot_after_receive_deadline`。被拒绝的档期不写占用。

裁决结果随回执持久化：顶层 `slot_booking` 含 `order_id, status(issued|partial|rejected), decisions[], rejected[], summary`；每条 `locker_rotation` 行附带 `slot` 裁决对象并平铺 `start_at`、`open_at`、`cabinet_start_at`、`early_reservation`、`sanitation_until`；`selection.tray_choices` 同步带 `start_at`。全部档期被拒时 HTTP 仍为 200，`outcome='slot_adjudication_rejected'`，原因在 `slot_booking.rejected` 与 `details.reason_counts`。

回读：`GET /api/chill/receipt?request_id=…` 返回的回执行内即可看到启柜时刻；`GET /api/chill/order?order_id=…` 返回单号状态与完整回执。

交还：`POST /api/chill/feedback`（或语义别名 `POST /api/chill/return`）的 `kind` 取 `return`（别名 `handover`、`release`、`give_back` 等，需在策略 `actions` 中登记），`item_id` 为回执中的冷柜标识。首次交还写入 `cabinet_returns` 并把该单号该柜的占用置为 `returned`，响应 `booking.sanitation_end` 即消毒完成/最早启柜时刻；同一 `action_id` 重试返回 `duplicate=true` 且不重写交还锚点，因此重试不会延长等待。`acknowledge`/`confirm` 仅留痕，签发时已扣盘，不重复扣减。

管理面目录条目可带 `sanitation_seconds` 或 `sanitation_minutes` 覆盖单柜消毒时长；策略文件 `configs/policy.json` 的 `sanitation_minutes` 是全局缺省。
