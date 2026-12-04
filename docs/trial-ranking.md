# 试摆记录与按釉系学排序

展务试摆时会把同一张候选单（`candidate_snapshots`）里的两只合格杯摆在一起比对，有时最终挑的是原规则排在后头的那只。系统把这对杯子、选中项以及当时的色差（`delta_e`）和高度差（`height_delta`）冻结为一条试摆记录，再按釉系学习一个可发布、可撤回失效的排序排法。

## 记录试摆

`trial.record`（admin/operator；别名 `trial.create`、`trial.log`、`trial.place`、`trial.pair`、`match.trial` 等）：

```json
{"trial": "TRIAL-1", "snapshot": "QUERY-FIRST",
 "cup_a": "CUP-ALPHA", "cup_b": "CUP-BETA", "chosen": "CUP-BETA",
 "note": "展务挑了排后头的杯"}
```

- `cups` 也可以用恰好两个杯码的列表代替 `cup_a/cup_b`；选中项可用 `chosen`（或 `selected`/`pick`）。
- 两只杯必须互不相同、属于候选单所在釉系，并且都在该候选单冻结的候选列表中；`chosen` 必须是二者之一。否则分别返回 `trial_pair`、`trial_choice`、`trial_family`、`trial_cup_not_on_snapshot`。
- 记录保存候选单当时的 `delta_e`、`height_delta`、原始 `distance` 与测量指纹，以及该空位当时的 `delta_limit`、`height_limit`。之后色卡改版或杯体重测都不会改写证据。
- 只出现在记录里的杯才提供偏好信号；**没摆过的杯不算落选**，学习排法仍然给全部合格杯排先后。

查询用 `trial.view`（按 `trial`）与 `trial.list`（可按 `family`/`snapshot`/`state` 过滤，viewer 可读）。

## 学排序与发布

原规则的排序分是 `色差占阈 + 0.25 * 高度占阈`。学习排法保持色差权重为 1，只从有效试摆中拟合高度权重 `w`：

```
score = delta_e / delta_limit + w * height_delta / height_limit
```

对每条记录，把选中杯与配对杯的归一化特征相减；若选中杯色差更大、高度差更小（典型的“原排名靠后却被选中”的取舍），该记录给出 `w` 的下界 `(Δcolor_ratio +  margin) / (-Δheight_ratio)`。釉系权重取所有下界的最大值，并以原规则的 `0.25` 为底；互相矛盾的证据会产生 `conflicting_evidence`，此时收窄到可行边界。权重与每条证据的推导一并存入 `rank_methods.evidence`，方法指纹覆盖釉系、版本、权重与来源记录。

- `ranking.learn`（admin/operator；别名 `rank.learn`、`ranking.compute`）从该釉系全部 `active` 记录（或 body 指定的 `trials`）生成一条 `draft` 排法，返回权重与证据。
- `ranking.publish`（仅 admin；别名 `rank.publish`、`ranking.release`、`ranking.activate`、`method.publish` 等）有两种用法：
  1. 带已存在的 `method` 码：发布该草稿/旧排法，发布前逐条复核来源试摆仍是 `active`；
  2. 只给 `family`（可带 `method` 码与 `trials`）：在同一写事务内从当前有效记录直接学习并发布新版本。
- 发布成功后，`rank_current` 指向该釉系的新排法，旧的在线排法置为 `superseded`。
- `ranking.current`（别名 `rank.current`、`ranking.view`）返回当前在线排法；没有可用排法时 `using_original_rules=true`，`ranking` 为原规则描述（权重 `1.0/0.25`）。`ranking.list` 列出全部版本与来源。

## 查杯时如何使用排法

`match.rank` 仍先走同一套实物资格筛选（釉系、色卡版本、表面、色带、高度带、库存状态、现行占用），只对**合格杯**重新打分排序：

- 釉系存在在线学习排法时，候选的 `distance` 改为学习分（另存 `original_distance` 与 `learned_score`、`ranked_by`），响应顶层给出 `rank_method` 码与 `ranking_method` 描述符；
- 没有在线排法时完全沿用原规则，`ranking_method.kind="original"`；
- 每张 `candidate_snapshots` 新增 `rank_method` 与 `rank_method_detail` 两列，冻结当时实际使用的排法描述；候选结果 JSON 本身也冻结了排序。

`match.snapshot`（别名 `match.archive`、`rank.snapshot`、`ranking.snapshot`）返回旧候选单冻结的完整排序结果与所用排法，即使该排法后来失效也可查。`match.view` 与 `match.verify` 继续按冻结指纹校验。

## 撤回与并发

`trial.withdraw`（admin/operator；别名 `trial.revoke`、`trial.cancel`、`trial.remove`）把记录置为 `withdrawn`，并在**同一事务**内：

1. 找到所有引用该记录的 `rank_method_sources`，把未失效的排法置为 `invalid`，记录 `invalidated_at` 与原因；
2. 删除指向失效排法的 `rank_current` 指针。

因此撤回提交后，用过该记录的排法立即失效；在重新学习并发布可用排法之前，该釉系的 `match.rank` 照原规则查杯。重复撤回是幂等返回。

撤回与发布并发时，每个命令都在 `storage.transaction` 的 `BEGIN IMMEDIATE` 写锁内完成“复核来源状态 → 写排法/指针”或“撤回 → 级联失效”。两种交错都满足不变量：

- 发布先提交：排法上线后被撤回事务级联置 `invalid` 并摘除指针；
- 撤回先提交：发布的来源复核发现 `withdrawn` 记录，抛出 `ranking_source_withdrawn`（发布已失效草稿则为 `ranking_invalid`），事务回滚，含撤回记录的排法不能上线。

数据库层另有 `rank_method_sources` 主键与 `rank_current` 指针保证来源关联完整；并发测试见 `tests/test_trial_ranking.py`。
