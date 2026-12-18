// element-plus 的根入口（es/index.mjs）是个大 barrel，里面还有 components 数组 + install，
// 实测无法被 tree-shaking 掉（打成包仍有 Watermark / Transfer 等未使用组件）。
// 项目里所有 `from 'element-plus'` 的调用点都指向本文件（见 vite.config.ts 的 alias），
// 这里只从深层模块转出真正用到的 API，新增 API 时补到这里。
export { ElMessage } from 'element-plus/es/components/message/index'
export { ElMessageBox } from 'element-plus/es/components/message-box/index'