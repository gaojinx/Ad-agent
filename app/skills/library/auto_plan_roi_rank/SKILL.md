---
name: plan_roi_rank
title: 计划投产比排名
description: 按计划维度对投产比排序，找出表现最差或最优的计划。
keywords:
- 投产比
- 最差
- 最好
- 排名
- 计划
- roi
priority: 1
auto: true
created_at: '2026-12-08T14:53:35'
sources:
- 上周投产比最差的三个计划是哪些
---

- 按 plan_id/plan_name 维度聚合计算投产比（revenue/cost）
- 按投产比升序取最差 N 个或降序取最优 N 个
- 输出时附带消耗、收入、投产比三项指标
- 可补充环比变化，标注投产比低于阈值（如 1.2）的计划
- 给出收缩/扩大预算的建议
