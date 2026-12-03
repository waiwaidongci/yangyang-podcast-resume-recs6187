# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 重剪同源片段与实听区间

新增动作（每个动作均有若干同义别名，`GET /v1/actions` 返回完整列表）：

| 动作 | 作用 | 关键输入 / 输出 |
| --- | --- | --- |
| `mark-segments` | 登记编辑标出的同源片段 | `source_episode`、`target_episode`、`segments[{source_start,source_end,target_start,target_end}]`；返回 `created`、`segments`、`booking_seq` |
| `replace-edition` | 重剪接替原版：登记映射并默认下架旧版 | 额外支持 `withdraw_source`、`withdrawn_at`；返回 `replaced`、`booking_sequence` |
| `segment-map` / `segment-maps` / `edition-segments` | 回读映射 | 按 `map_id` 或 `source_episode`+`target_episode` / `story` 查询 |
| `record-listening` | 上报一条真实实听区间 | `id`、`listener`、`episode`、`start_seconds`、`end_seconds`、`played_at` |
| `backfill-listening` | 离线补传实听区间批次 | `intervals[]`（或单条扁平字段）、可选 `batch_id`；返回 `submitted/recorded/replayed` |
| `listening-intervals` | 回读区间台账 | `listener`、`as_of`、可选 `story`/`episode` |
| `segment-coverage` / `resume-position` | 合并覆盖与首未听位置 | 输出 `resume_seconds`、`complete`、`covered_ranges`、`gaps`、`sources` |
| `clear-episode` | 听众放行开播后续集 | 门禁不通过返回 `cleared:false`、`reason:"prerequisite-gaps"` 与 `gate`；通过返回 `cleared:true`、`reason`（`series-start`/`prerequisites-completed`/`prerequisites-covered`/`already-opened`）、`booking_sequence` |
| `clearance-records` | 回读放行台账 | `{listener, clearances[{story,episode,reason,basis,booking_sequence,...}]}` |
| `booking-timeline` | 回读入账先后 | `bookings[{sequence,kind,listener,story,episode,detail,booked_at}]`，按 `sequence` 倒序 |
| `resume-readback` | 续听队列回读 | 每条续听含 `episode`、`resume_seconds`、`resume_basis`、`clearance_reason`、`clearance`、`coverage` |

新的门禁剔除原因码为 `prerequisite-gaps`（前情合并覆盖仍有缺口）；已有放行记录或
听众已开播的后续集按 `clearance_reason` 祖父保留。`resume-queue` 与 `queue-groups`
的每个队列项新增 `resume_basis`、`clearance_reason`、`clearance`，区间合并生效时
另带 `coverage`。`map-playback` 在存在区间映射时把 `seconds` 置为新版第一处未听
位置并返回 `basis:"segment-interval-merge"`，否则维持点位比例映射
（`basis:"ratio-point"`）。

补传校验：区间端点为整数秒且 `0 <= start < end <= duration`；下架版本的补传
时间不得晚于 `withdrawn_at`，所有区间不得早于发布时间。区间以客户端 id 或内容
哈希幂等，同 id 不同内容返回 422，重复提交只计一次。
