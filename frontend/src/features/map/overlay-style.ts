/* 地图浮层统一外观（DESIGN.md §4）。只有这些小浮层可以用 backdrop-blur。
 *   pill  —— 单行触发器（图层、搜索、坐标、展开面板）：胶囊形
 *   glass —— 多行或会展开的容器（地图切换、缩放栈）：大圆角 */
const surface = 'map-glass-surface border bg-card/90 backdrop-blur-md'
export const pill = `rounded-full ${surface}`
export const glass = `rounded-2xl ${surface}`
