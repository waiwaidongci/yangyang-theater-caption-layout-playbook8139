# 剧院座椅字幕屏换语操作指南的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`find-caption-control-playbook` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `open-evidence-shelf` | `clock` |
| 2 | `register-audience` | `epoch` |
| 3 | `stage-caption-guide-layouts` | `accepted`、`rejected` |
| 4 | `stage-caption-guide-layouts` | `replayed` |
| 5 | `publish-caption-guide-layouts` | `generation` |
| 6 | `find-caption-control-playbook` | `decision`、`edition` |
| 7 | `open-caption-layout-file` | `turn`、`decision` |
| 8 | `prepare-evidence-copy` | `status` |
| 9 | `issue-evidence-copy` | `status` |
| 10 | `stage-caption-guide-layouts` | `accepted` |
| 11 | `find-caption-control-playbook` | `decision`、`generation` |
| 12 | `publish-caption-guide-layouts` | `generation` |
| 13 | `read-current-evidence` | `changed`、`decision` |
| 14 | `issue-evidence-copy` | HTTP 410 |
| 15 | `refine-evidence-question` | `turn` |
| 16 | `revoke-audience` | `epoch` |
| 17 | `read-current-evidence` | HTTP 403 |

## 观众加权可达复核演示

`python3 -m service --db state/review.sqlite3 demo --scenario fixtures/review.json`
在全新数据库上演今晚预演：登记双语种指南与三名观众档案，登记场次（今晚订座 170
人为准，上周入座 130 人记为低估），首跑复核产生版本 1，同场重跑不新增；补入重复
资料发布后覆盖率不变（版本 2），更正发布使中文确认步骤冲突、旧路径失效（版本 3），
旧版本仍可回查且标记 `current: false`。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `open-evidence-shelf` | `clock` |
| 2–4 | `register-audience` | `epoch` |
| 5 | `stage-caption-guide-layouts` | `accepted` |
| 6 | `publish-caption-guide-layouts` | `generation` |
| 7 | `advance-evidence-clock` | `clock` |
| 8 | `open-reach-session` | `roster.selected`、`roster.alternates` |
| 9 | `run-reach-review` | `version`、`totals`（可读 150 / 不可达 20） |
| 10 | `run-reach-review` | `computed: false`（同场重跑不新增） |
| 11–12 | 重复资料提交并发布 | `accepted`、`generation` |
| 13 | `run-reach-review` | 版本 2，覆盖率不变 |
| 14–15 | 更正提交并发布 | `accepted`、`generation` |
| 16 | `run-reach-review` | 版本 3，中文路径冲突、覆盖率下降 |
| 17 | `show-reach-review`（版本 1） | `current: false`，旧人数可回查 |
| 18 | `show-reach-review` | `version`、`current: true` |
