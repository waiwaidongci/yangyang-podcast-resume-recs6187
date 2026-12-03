# 播客收听进度操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `create-story` | created |
| 2 | `create-story` | created |
| 3 | `create-story` | created |
| 4 | `publish-episode` | created |
| 5 | `publish-episode` | created |
| 6 | `publish-episode` | created |
| 7 | `publish-episode` | created |
| 8 | `publish-profile` | revision |
| 9 | `check-edition` | eligible, reason |
| 10 | `record-playback` | recorded |
| 11 | `queue-groups` | continuations, discovery |
| 12 | `withdraw-episode` | withdrawn |
| 13 | `map-playback` | mapped, seconds |
| 14 | `queue-groups` | continuations |
| 15 | `record-playback` | recorded |
| 16 | `check-edition` | eligible |
| 17 | `publish-profile` | revision |
| 18 | `queue-groups` | profile_revision, continuations, discovery |

## 重剪片段合并与放行场景

```sh
python3 -m service --db state/recut.sqlite3 demo --scenario fixtures/recut-segments.json
```

`fixtures/recut-segments.json` 共 21 步，按顺序覆盖：建档两集与原版/重剪版；
`mark-segments` 登记两段同源映射（1200 秒原版 ↔ 900 秒重剪）；上报
`[0,400)`、`[500,1200)` 两段实听并在缺口 `[400,500)` 内有一次拖动定位；
下架原版（截止 `2026-12-02T10:30:00Z`）。此时合并到新版的已听区间为
`[0,300)` 与 `[375,900)`，`segment-coverage` 与 `map-playback` 的续播点都是
`300`（缺口 `[300,375)`），拖动点位映射值 338 不会被采用。

随后 `clear-episode` 第二集返回 `cleared:false`、`reason:"prerequisite-gaps"`，
`queue-groups` 把第二集计入 `prerequisite-gaps` 剔除；重复补传已有区间返回
`recorded:0,replayed:2`（重试不重复计入）；补齐 `[400,500)` 后覆盖完整
（续播点 900），再次放行得到 `reason:"prerequisites-covered"`，队列恢复第二集。
晚于下架时间的补传步骤声明 `error: 422`，由场景执行器校验业务拒绝。

并发顺序由 `booking-timeline` 的单调 `sequence` 裁定：先入账的
`clearance` 不会被后入账的 `edition-replaced` 追溯撤销，已放行后续集在
`resume-queue`/`resume-readback` 中继续携带 `clearance_reason` 与续播位置。
