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
