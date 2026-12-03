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
