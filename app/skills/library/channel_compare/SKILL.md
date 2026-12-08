---
name: channel_compare
title: 渠道对比
description: 多渠道或多计划横向对比，输出同口径指标并指出差异
keywords: [对比, 比较, 哪个渠道, 哪个计划, 差异, 相比, vs]
priority: 5
---

- 按对比维度（channel、plan_name 或 creative_title）分组聚合，输出 cost、leads、cpl、ctr、cvr 等同口径指标列。
- 使用 ORDER BY 明确排序（默认消耗降序），排名类问题用 LIMIT。
- 问句同时出现两个及以上具体对象时，结果必须逐对象返回，不能把对象全写进 WHERE 只返回一行。
- 报告需指出最高/最低对象、差距幅度和可能原因，避免只罗列数字。
