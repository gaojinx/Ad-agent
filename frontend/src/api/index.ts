// API 直通层：全部导出直接来自真实实现模块（mock 层已移除）。
// 历史上这里维护过一套 VITE_USE_MOCK 本地模拟实现（约 1300 行），
// 两个环境长期为 false 后已删除；联调请启动后端服务。

export * from './chat'
export * from './notices'
export * from './auth'
export * from './materials'
export * from './videoStudio'
