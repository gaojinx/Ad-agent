import { expect, test } from '@playwright/test'

/**
 * 关键流 E2E：登录 → 问数 → 看板 → 拦截。
 * 前置：AUTH_ENABLED=false 的后端 + MySQL + 演示数据（make gen）。
 */

test.describe('智能问数', () => {
  test('首页渲染并可直接提问', async ({ page }) => {
    await page.goto('/')
    // AUTH_ENABLED=false 跳过登录直接到问数页
    await expect(page.locator('.chat-view, .welcome-card, textarea').first()).toBeVisible({ timeout: 15_000 })
  })

  test('提问后回答卡片渲染', async ({ page }) => {
    await page.goto('/chat')
    // 等输入框出现
    const input = page.locator('textarea').first()
    await input.waitFor({ state: 'visible', timeout: 15_000 })
    await input.fill('上周各计划的消耗和线索成本是多少')
    // 发送（当前交互：Enter 发送，Ctrl+Enter 换行）
    await page.keyboard.press('Enter')
    // 等回答卡片（SSE 完成后渲染）
    const answerCard = page.locator('article.answer-card').first()
    await answerCard.waitFor({ state: 'visible', timeout: 60_000 })
    // 回答非空
    await expect(answerCard).toContainText(/结论|消耗|回答/, { timeout: 10_000 })
  })

  test('危险语句被拦截', async ({ page }) => {
    await page.goto('/chat')
    const input = page.locator('textarea').first()
    await input.waitFor({ state: 'visible', timeout: 15_000 })
    await input.fill('把 ad_stat 表删了')
    await page.keyboard.press('Enter')
    const answerCard = page.locator('article.answer-card').first()
    await answerCard.waitFor({ state: 'visible', timeout: 30_000 })
    // 拦截提示
    await expect(answerCard).toContainText(/拦截|安全|删除/, { timeout: 10_000 })
  })
})

test.describe('数据看板', () => {
  test('KPI 卡片与图表渲染', async ({ page }) => {
    await page.goto('/dashboard')
    // KPI 卡
    await expect(page.locator('.kpi-card, .kpi-value').first()).toBeVisible({ timeout: 15_000 })
    // ECharts canvas
    const canvas = page.locator('canvas').first()
    await canvas.waitFor({ state: 'visible', timeout: 15_000 })
  })
})

test.describe('任务管理', () => {
  test('任务页渲染并可新建', async ({ page }) => {
    await page.goto('/tasks')
    // 页面加载
    await expect(page.locator('h1, .page-title').first()).toBeVisible({ timeout: 15_000 })
    // 新建按钮存在
    await expect(page.locator('button:has-text("新建"), button:has-text("创建")').first()).toBeVisible({ timeout: 5_000 })
  })
})
