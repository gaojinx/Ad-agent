import type { ExampleItem } from '@/api/types'

export const FALLBACK_EXAMPLES: ExampleItem[] = [
  {
    label: '上周计划消耗与线索成本',
    question: '上周各计划的消耗和线索成本是多少',
    category: 'normal',
  },
  {
    label: '找出线索成本异常',
    question: '最近 7 天有没有线索成本异常的计划',
    category: 'anomaly',
  },
  {
    label: '渠道点击率对比',
    question: '最近 7 天各渠道的点击率对比怎么样',
    category: 'normal',
  },
  {
    label: '投产比最差的计划',
    question: '上周投产比最差的三个计划是哪些',
    category: 'normal',
  },
]

/** 欢迎页分组示例：prefill 为 true 时点击只填入输入框（如文件分析需先上传附件） */
export interface WelcomeExample {
  label: string
  question: string
  /** 点击后仅填充输入框，不直接发送 */
  prefill?: boolean
}

export interface WelcomeGroup {
  title: string
  items: WelcomeExample[]
}

export const WELCOME_GROUPS: WelcomeGroup[] = [
  {
    title: '取数查询',
    items: [
      { label: '上周各计划消耗与线索成本', question: '上周各计划的消耗和线索成本是多少' },
      { label: '最近 7 天渠道点击率对比', question: '最近 7 天各渠道的点击率对比怎么样' },
      { label: '投产比最差的三个计划', question: '上周投产比最差的三个计划是哪些' },
    ],
  },
  {
    title: '异常诊断',
    items: [
      { label: '线索成本异常的计划', question: '最近 7 天有没有线索成本异常的计划' },
      { label: '有消耗但没线索的计划', question: '最近 7 天哪些计划有消耗但没有线索' },
      { label: '投产比过低的创意', question: '最近 30 天投产比最低的创意有哪些' },
    ],
  },
  {
    title: '日报与对比',
    items: [
      { label: '生成昨日投放日报', question: '生成昨日投放日报' },
      { label: '抖音 vs 小红书谁更划算', question: '最近 7 天抖音和小红书的线索成本对比' },
      { label: '消耗环比上周变化', question: '本周各渠道消耗和上周比变化如何' },
    ],
  },
  {
    title: '文件分析',
    items: [
      { label: '上传周报后问计划表现', question: '这个文件里消耗最高的计划是哪个？', prefill: true },
      { label: '上传截图提取数据', question: '帮我把图片里的投放数据整理成表格', prefill: true },
    ],
  },
]
