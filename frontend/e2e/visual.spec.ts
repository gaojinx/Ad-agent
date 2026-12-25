import { expect, test, type Page } from '@playwright/test'

/**
 * 视觉基线：锁定关键页面的静态外观（导航分组、看板操作区、通用设置卡片）。
 *
 * - 通过 page.route 固定鉴权与业务数据，截图不随数据库/登录态变化；
 * - 只截取稳定的 UI 容器，避免数值变化导致基线频繁失效；
 * - 关闭动效（reducedMotion + animations: 'disabled'），保证截图可重复；
 * - 有意改设计时执行：`npm run test:visual -- --update-snapshots`，并把新快照纳入 review。
 */

const authConfig = {
  auth_enabled: false,
  captcha_ttl_sec: 180,
  token_ttl_hours: 720,
  register_enabled: true,
  register_bonus_credits: 10,
  register_invite_required: false,
  tokens_per_credit: 10000,
  deploy_id: 'visual-baseline',
}

const kpis = [
  { key: 'cost', label: '消耗', value: 12000, display: '12,000', unit: '元', good_when: 'down', delta: 3.2 },
  { key: 'leads', label: '线索数', value: 120, display: '120', unit: '条', good_when: 'up', delta: -1.8 },
  { key: 'cpl', label: '线索成本', value: 100, display: '100.00', unit: '元', good_when: 'down', delta: 5.1 },
  { key: 'roi', label: '投产比', value: 2.4, display: '2.40', unit: '', good_when: 'up', delta: 0.6 },
]

const trend = Array.from({ length: 7 }, (_, index) => ({
  date: `2026-12-0${index + 1}`,
  cost: 1500 + index * 100,
  leads: 15 + index,
  cpl: 100 - index,
  roi: 2 + index / 10,
}))

const channels = [
  { channel: 'douyin', label: '抖音', cost: 8000, leads: 80, cpl: 100, ctr: 0.02, roi: 2.6 },
  { channel: 'kuaishou', label: '快手', cost: 4000, leads: 40, cpl: 100, ctr: 0.018, roi: 2.2 },
]

const plans = [
  { plan_name: '新品A-秋冬', channel: 'douyin', channel_label: '抖音', cost: 6000, leads: 60, cpl: 100, ctr: 0.021, cvr: 0.05, roi: 2.7 },
  { plan_name: '新品B-通勤', channel: 'kuaishou', channel_label: '快手', cost: 3500, leads: 35, cpl: 100, ctr: 0.019, cvr: 0.04, roi: 2.1 },
  { plan_name: '老客复购', channel: 'douyin', channel_label: '抖音', cost: 2500, leads: 25, cpl: 100, ctr: 0.02, cvr: 0.06, roi: 2.3 },
]

async function mockApp(page: Page): Promise<void> {
  await page.route('**/api/auth/config', (route) =>
    route.fulfill({ json: authConfig }),
  )
  await page.route('**/api/auth/preferences', (route) =>
    route.fulfill({ json: { preferences: { onboarding_seen: true, theme: 'light' } } }),
  )
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { user: null } }))
  await page.route('**/api/sessions**', (route) =>
    route.fulfill({ json: { items: [], has_more: false } }),
  )
  await page.route('**/api/notices', (route) => route.fulfill({ json: { items: [] } }))
  await page.route('**/api/tasks', (route) => route.fulfill({ json: { items: [] } }))
  await page.route('**/api/skills', (route) => route.fulfill({ json: { items: [] } }))
  await page.route('**/api/knowledge**', (route) => route.fulfill({ json: { items: [] } }))
  await page.route('**/api/examples', (route) => route.fulfill({ json: { items: [] } }))
  await page.route('**/api/health', (route) => route.fulfill({ json: { status: 'ok' } }))
  await page.route('**/api/usage/summary**', (route) =>
    route.fulfill({ json: { items: [], total_tokens: 0, requests: 0 } }),
  )
  await page.route('**/api/targets', (route) =>
    route.fulfill({
      json: { targets: [], metrics: [], ops: [], scopes: [], periods: [], channels: [] },
    }),
  )
  await page.route('**/api/budget/suggestions**', (route) =>
    route.fulfill({
      json: {
        ok: true,
        days: 7,
        date_start: '2026-12-01',
        date_end: '2026-12-07',
        roi_floor: 1.2,
        cpl_threshold: 120,
        summary: {},
        items: [],
        note: '',
      },
    }),
  )
  await page.route('**/api/reports/digest/subscription', (route) =>
    route.fulfill({
      json: {
        subscription: { enabled: false, frequency: 'daily', time: '09:00', weekday: 0 },
        frequencies: [],
        weekdays: [],
        last_result: null,
        last_sent_date: '',
        history: [],
      },
    }),
  )
  await page.route('**/api/dashboard/summary**', (route) =>
    route.fulfill({
      json: {
        ok: true,
        days: 7,
        start_date: '2026-12-01',
        end_date: '2026-12-07',
        generated_at: '2026-12-07T18:00:00',
        kpis,
        trend,
        channels,
        plans,
        anomalies: [],
        targets: [],
      },
    }),
  )
}

test.describe('视觉基线', () => {
  test.use({ reducedMotion: 'reduce', colorScheme: 'light' })

  test.beforeEach(async ({ page }) => {
    await mockApp(page)
  })

  test('侧栏导航入口', async ({ page }) => {
    await page.goto('/chat')
    const nav = page.locator('.sider-main-menu')
    await expect(nav).toBeVisible()
    await expect(nav.locator('.el-menu-item')).toHaveCount(8)
    await expect(nav).toHaveScreenshot('nav-groups.png', { animations: 'disabled' })
  })

  test('数据看板操作区', async ({ page }) => {
    await page.goto('/dashboard')
    const actions = page.locator('.dash-actions')
    await expect(actions).toBeVisible()
    await expect(actions.locator('.dash-range-btn')).toHaveCount(4)
    await expect(actions).toHaveScreenshot('dashboard-actions.png', { animations: 'disabled' })
  })

  test('设置中心 · 通用设置', async ({ page }) => {
    await page.goto('/settings/personal?tab=general')
    const pane = page.locator('.settings-hub-pane.is-active')
    await expect(pane).toBeVisible()
    await expect(page.getByRole('tab', { name: '通用设置' })).toHaveAttribute('aria-selected', 'true')
    // 等页签滑块指示器与面板淡入动画结束
    await page.waitForTimeout(450)
    await expect(pane).toHaveScreenshot('settings-general.png', { animations: 'disabled' })
  })
})
