/** 常见投放字段英文名 → 中文展示名（用于报告表格与结果表头的回退翻译） */
export const FIELD_LABELS: Record<string, string> = {
  date: '日期',
  stat_date: '日期',
  day: '日期',
  plan_name: '计划名称',
  plan: '计划',
  plan_id: '计划 ID',
  account_id: '账号ID',
  account_name: '账号名称',
  customer_id: '客户ID',
  customer_name: '客户名称',
  order_amount: '下单金额',
  play_count: '播放量',
  play_cnt: '播放量',
  play: '播放量',
  interaction_count: '互动量',
  interaction: '互动量',
  interact_cnt: '互动量',
  follower_gain: '涨粉数',
  fans_add: '涨粉数',
  fans_added: '涨粉数',
  fans_gained: '涨粉数',
  followers_count: '涨粉数',
  fans_gain: '涨粉数',
  followers: '涨粉数',
  fans_cnt: '涨粉数',
  fans_count: '涨粉数',
  fans: '涨粉数',
  cpc: '单次点击成本',
  app_cost: '应用唤起成本',
  live_reservation: '直播预约数',
  live_reservation_cost: '直播间预约成本',
  play_cost: '播放成本',
  play_rate: '播放率',
  play_interaction_count: '播放互动量',
  play_interaction_rate: '播放互动率',
  play_interaction_cost: '播放互动成本',
  fans_cost: '涨粉成本',
  comment_click: '评论点击数',
  comment_click_count: '评论点击数',
  comment_click_cost: '评论点击成本',
  comment_click_rate: '评论点击率',
  creative_name: '创意名称',
  creative: '创意',
  campaign: '推广系列',
  ad_group: '广告组',
  channel: '渠道',
  channel_name: '渠道',
  cost: '消耗',
  spend: '消耗',
  leads: '线索数',
  lead: '线索数',
  cpl: '线索成本',
  ctr: '点击率',
  cvr: '转化率',
  roi: '投产比',
  roas: '投产比',
  impression: '曝光量',
  impressions: '曝光量',
  click: '点击量',
  clicks: '点击量',
  conversion: '转化数',
  conversions: '转化数',
  cpm: '千次展示成本',
  cpa: '转化成本',
  revenue: '收入',
  gmv: '成交额',
  budget: '预算',
  bid: '出价',
  status: '状态',
  region: '地域',
  province: '省份',
  city: '城市',
  age: '年龄段',
  gender: '性别',
  device: '设备',
  audience: '受众',
  material: '素材',
  landing_page: '落地页',
  name: '名称',
  value: '数值',
  total: '合计',
}

/** 渠道取值的英文枚举 → 中文（仅整格精确匹配时替换） */
export const CHANNEL_VALUE_LABELS: Record<string, string> = {
  douyin: '抖音',
  xiaohongshu: '小红书',
  kuaishou: '快手',
  wechat_channels: '视频号',
  toutiao: '头条',
  bilibili: 'B站',
}

/** 字段名转中文；未命中映射时原样返回 */
export function fieldLabel(key: string): string {
  const normalized = key.trim().toLowerCase().replace(/[*`]/g, '')
  return FIELD_LABELS[normalized] ?? key.trim()
}

/** 优先使用后端给的中文标签；旧缓存里 label 等于英文 key 时回退到本地词典 */
export function displayLabel(key: string, label?: string): string {
  const value = String(label ?? '').trim()
  if (value && value.toLowerCase() !== key.trim().toLowerCase()) return value
  return fieldLabel(key)
}

/** 单元格取值转中文（仅对已知渠道枚举整格生效） */
export function cellLabel(value: string): string {
  const normalized = value.trim().toLowerCase()
  return CHANNEL_VALUE_LABELS[normalized] ?? value
}

/**
 * 将 markdown 表格的表头字段名与渠道取值翻译为中文。
 * 仅处理 GFM 表格：表头行 + 分隔行的结构，其余内容原样保留。
 */
export function translateMarkdownTables(markdown: string): string {
  const lines = markdown.split('\n')
  const separatorPattern = /^\s*\|[\s:|-]+\|\s*$/
  const rowPattern = /^\s*\|(.+)\|\s*$/

  const mapCells = (line: string, map: (cell: string) => string): string => {
    const match = rowPattern.exec(line)
    if (!match) return line
    return `|${match[1]
      .split('|')
      .map((cell) => (cell.trim() ? map(cell) : cell))
      .join('|')}|`
  }

  for (let i = 0; i < lines.length; i += 1) {
    if (!rowPattern.test(lines[i]) || !separatorPattern.test(lines[i + 1] ?? '')) continue

    // 表头行：字段名映射
    lines[i] = mapCells(lines[i], (cell) => ` ${fieldLabel(cell)} `)

    // 数据行：渠道枚举值映射
    for (let j = i + 2; j < lines.length; j += 1) {
      if (!rowPattern.test(lines[j])) break
      lines[j] = mapCells(lines[j], (cell) => ` ${cellLabel(cell)} `)
    }
  }

  return lines.join('\n')
}
