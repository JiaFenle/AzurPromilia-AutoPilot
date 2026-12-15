import type { ConfigItem, ConfigSchema } from './types'

export const ESC_BYPASS_CONFIG_KEY = '跳过 Esc 熔断（实验）'
export const ESC_RECOVERY_CONFIG_KEY = '报错时校验 Esc 菜单'

// 只过滤设置页的展示；后端 schema、默认值与已有配置继续保留兼容。
const hiddenConfigKeys = new Set([
  '冲刺加速', '冲刺时长(秒)', '冲刺冷却(秒)',
  '运行模式',
  '扫描方式',
  '航线失败时自动跳至下一航线', // 旧后端兼容字段，不提供编辑入口。
  '输出坐标清单',
  '输出标注图',
  '画调试框',
  '_配准置信度阈值',
  '_配准重试时限(秒)',
  '_图标聚类距离(米)',
  '_最少观测次数',
  '_到点容差(米)',
  '_校准间隔站数',
  '_转向增益',
  '_转向死区(度)',
  '_转向校正间隔(秒)',
  '_单次转向限幅(像素)',
  '_单次运行时长上限(秒)',
  '_检测间隔(秒)',
  '地图',
  '校准策略',
  '巡航航线',
  '巡航控制方式',
  '镜头导航方案',
  '发现识别方式',
  '地图探索偏好',
  'B转身点按时长倍率',
  '启用旧版方案C',
  'A大角快速转向',
  'A跟随宽容恢复',
  'B大角两阶段转向',
  'B预测偏航恢复',
  // 模块卡单独展示及旧版 AA 开关；完整 categories 仍保留这些选择，供写队列与启动 token 使用。
  'AA报告发布',
  'AA持键续期',
  'AA转身控制',
  'AA发现领取',
  'AA定位影子',
  'AA图标掩膜影子',
  'AA跳变隔离影子',
  'AA蛋壳复核影子',
  'AA图标时序识别',
  'AA固定站点绑定',
  'AA平滑升降',
  'AA普通升降准入',
  'AA停车接回',
  'AA尺度定位备用',
  '_巡航航线选择',
  // 不再使用或不应手动改动的底层/旧定位链实验项（仍保留后端默认值兼容）。
  '米↔单位换算',
  '小地图可信分数',
  '小地图警戒分数',
  '小地图watch融合权重',
  '小地图低分连击上限',
  '盲推额度倍率',
  '小地图朝向算法',
  '_特殊巡航校准间隔秒',
  '_速度增益(实测)',
  '速度采样间隔(秒)',
  '饱食度采样间隔(秒)',
  'TP落地朝向覆盖',
  '固定镜头标识',
  '巡航测试按键时长(秒)',
  // 首次真实起飞弹窗写入的确认标记，不进设置页。
  '_起飞方式已确认',
  '极简统一飞控V2',
])

export interface SettingsSubgroupDef {
  title: string
  keys: readonly string[]
}

/** 设置页信息架构：按真实职责逐项归位，全部直接展开不折叠高级项。 */
export const settingsGroups: readonly {
  key: string
  title: string
  desc: string
  subgroups: readonly SettingsSubgroupDef[]
}[] = [
  {
    key: 'general',
    title: '通用与外观',
    desc: '外观主题、游戏语言、截图方式、提醒音与后台体验。',
    subgroups: [
      {
        title: '游戏与画面',
        keys: ['游戏语言', '截图后端', '游戏内巡航HUD', '游戏排除第一颗物理核心', '游戏进程优先级', '月卡自动领取时间'],
      },
    ],
  },
  {
    key: 'keybindings',
    title: '按键与热键',
    desc: '设置全局开始/停止任务快捷键、游戏内动作键位以及录制辅助按键。',
    subgroups: [
      {
        title: '全局任务快捷键',
        keys: ['启动热键', '急停热键', '调试叠加层热键'],
      },
      {
        title: '游戏内按键绑定',
        keys: [
          '按键_地图',
          '按键_交互',
          '按键_上升',
          '按键_下降',
          '按键_坐骑',
          '按键_星鸣技',
          '按键_星决技',
          '按键_奇波技能',
          '按键_冲刺',
        ],
      },
      {
        title: '录制辅助键',
        keys: ['F替代键'],
      },
    ],
  },
  {
    key: 'flight-patrol',
    title: '飞控与巡航',
    desc: '统一管理起飞移动、镜头适配、快速扫描以及异常保护恢复。',
    subgroups: [
      {
        title: '起飞与移动',
        keys: [
          '起飞方式',
          '飞行速度(单位)',
          '直线冲刺加速（实验）',
          '避障后重校准Z',
          '小地图留图间距(米)',
        ],
      },
      {
        title: '镜头适配',
        keys: [
          '镜头转向灵敏度(像素/度)',
          '镜头转向反向',
        ],
      },
      {
        title: '快速扫描',
        keys: ['快速扫描刷新', '快速扫描间隔(秒)', '快速扫描角色键'],
      },
      {
        title: '保护与容错',
        keys: ['_全图巡航时长上限(秒)', '航线失败处理', '单条航线最大重试次数', '看门狗自恢复次数', ESC_RECOVERY_CONFIG_KEY, ESC_BYPASS_CONFIG_KEY],
      },
    ],
  },
  {
    key: 'debug',
    title: '调试与排查',
    desc: '排查定位与识别问题时使用的辅助开关，日常建议保持关闭。',
    subgroups: [
      {
        title: '排查开关',
        keys: ['识别框叠加显示', '失败截图调试', '诊断模式'],
      },
    ],
  },
]

const advancedConfigKeys = new Set([
  ESC_RECOVERY_CONFIG_KEY,
  ESC_BYPASS_CONFIG_KEY,
  '飞行速度(单位)',
  '地面速度(单位)',
  '刹车点按时长(秒)',
  '镜头灵敏度在线标定',
  '镜头转向死区(度)',
  '镜头单次转向上限(像素)',
  '大地图校准间隔(秒)',
])

export const isConfigVisible = (key: string) => !hiddenConfigKeys.has(key)
export const isAdvancedConfig = (key: string) => advancedConfigKeys.has(key)
const experimentalConfigKeys = new Set([
  '发现识别模型',
  '小地图定位方案',
  '后台运行（实验）',
  '陆行镜头灵敏度自校准',
  'B实测航迹镜头纠正',
  '超级诊断模式',
  '战斗目标CNN切片采集',
  // 下沉至实验性选项的底层飞控与定位微调参数
  '3D地形防触底抬升',
  '地面速度(单位)',
  '停键点按S刹车',
  '刹车点按时长(秒)',
  '镜头灵敏度在线标定',
  '镜头转向死区(度)',
  '镜头单次转向上限(像素)',
  '镜头弧线过点',
  '终点允许小地图确认',
  '大地图校准间隔(秒)',
  '小地图图标遮挡掩膜',
])
export const isExperimentalConfig = (key: string) => experimentalConfigKeys.has(key)

/** 只描述配置分支，不从参数值、模块评分或历史报告猜测本轮运行结果。 */
export function configApplicability(item: ConfigItem) {
  return item.applicability
}

export const applicabilityLabels = {
  applicable: '当前配置适用',
  inapplicable: '当前配置不适用',
  compatibility: '兼容保留',
  unknown: '适用范围待核对',
} as const

// 简短直白的产品文案；冗余说明已精简，未知参数统一收进实验区。
const productCopy: Record<string, [string, string]> = {
  '识别框叠加显示': ['识别框叠加显示', '在游戏顶层实时标注识别命中框（排查用）。'],
  '起飞方式': ['起飞方式', '连续跳跃（默认）或长按跳跃。'],
  'F替代键': ['F替代键', '录制采集时替代 F 的测试键（默认 i）。'],
  '避障后重校准Z': ['避障后重校准Z', '撞墙避障后自动插旗测距修正高度。'],
  '陆行镜头灵敏度自校准': ['陆行镜头灵敏度自校准', '陆行边走边转时在线微调镜头灵敏度。'],
  '直线冲刺加速（实验）': ['直线 Shift 冲刺', '水平长直线路段自动点按冲刺。'],
  '飞行速度(单位)': ['飞行速度', '巡航参考速度，下轮生效。'],
  '地面速度(单位)': ['地面参考速度', '陆行录制与回放的参考水平速度。'],
  '停键点按S刹车': ['停止前进后刹车', '松开前进键后短按后退减速。'],
  '刹车点按时长(秒)': ['刹车时长（秒）', '后退键短按时长。'],
  '镜头转向灵敏度(像素/度)': ['镜头转向灵敏度', '镜头转向幅度与角度换算比例。'],
  '镜头转向反向': ['镜头反向转向', '转向方向相反时开启。'],
  '镜头灵敏度在线标定': ['自动校准镜头灵敏度', '运行时根据观测自动校准转向灵敏度。'],
  '镜头转向死区(度)': ['转向容差（度）', '误差在此范围内不调整镜头。'],
  '镜头单次转向上限(像素)': ['单次转向上限', '限制单次镜头转向幅度。'],
  '终点允许小地图确认': ['小地图确认终点', '允许用小地图定位确认终点。'],
  '镜头弧线过点': ['平滑通过航点', '平滑衔接相邻航段的镜头转向。'],
  'B实测航迹镜头纠正': ['实测航迹镜头纠正', '根据实测航迹纠正镜头偏差。'],
  '小地图图标遮挡掩膜': ['小地图图标遮挡掩膜', '过滤高亮图标（可能误遮水域地形）。'],
  '大地图校准间隔(秒)': ['大地图复核间隔（秒）', '需要复核时的大地图检查间隔。'],
  '_特殊巡航校准间隔秒': ['特殊巡航复核间隔（秒）', '特殊巡航的位置复核间隔。'],
  '米↔单位换算': ['距离单位换算', '地图单位与米的换算关系。'],
  '_速度增益(实测)': ['速度换算校正', '实测速度的换算比例。'],
  '速度采样间隔(秒)': ['速度采样间隔（秒）', '速度读数采样间隔。'],
  '饱食度采样间隔(秒)': ['饱食度采样间隔（秒）', '饱食度读数采样间隔。'],
  'TP落地朝向覆盖': ['传送落地朝向', '已保存的传送点朝向校准数据。'],
  '固定镜头标识': ['定位缓存标识', '区分已有定位校准缓存。'],
  '巡航测试按键时长(秒)': ['校准动作时长（秒）', '校准动作持续时间。'],
  '截图后端': ['截图后端', '前台画面采集方式，默认自动即可。'],
  '游戏内巡航HUD': ['游戏内巡航HUD', '在游戏画面上方显示巡航状态条。'],
  '游戏排除第一颗物理核心': ['游戏排除第一颗物理核心', '检测到游戏窗口时自动排除第一颗物理核心，减轻前台卡顿（保存后生效）。'],
  '游戏进程优先级': ['游戏进程优先级', '游戏启动后自动设置进程优先级，默认保持系统正常优先级。'],
  '月卡自动领取时间': ['月卡自动领取时间', '每日指定整点前后 5 分钟自动点击月卡/奖励弹窗（默认 4 点，可选关闭）。'],
  '急停热键': ['停止任务快捷键', '全局急停并释放按键（留空关闭）。'],
  '启动热键': ['开始任务快捷键', '全局启动当前任务（留空关闭，如 F7）。'],
  '调试叠加层热键': ['调试叠加层热键', '默认未绑定，可手动设置。游戏在前台时按热键切换两级调试叠加层（性能监控和关闭），默认禁用。'],
  '按键_地图': ['地图', '默认 M'],
  '按键_交互': ['交互 / 星鸣合击', '默认 F'],
  '按键_上升': ['跳跃 / 上升', '默认 Space'],
  '按键_下降': ['下降', '默认 Ctrl'],
  '按键_坐骑': ['召唤坐骑', '默认 T'],
  '按键_星鸣技': ['星鸣技', '默认 E'],
  '按键_星决技': ['星决技', '默认 R'],
  '按键_奇波技能': ['奇波技能', '默认 Q'],
  [ESC_BYPASS_CONFIG_KEY]: [
    ESC_BYPASS_CONFIG_KEY,
    'Esc 校验未通过时仍尝试跳线（需先开启上方开关）。',
  ],
  [ESC_RECOVERY_CONFIG_KEY]: [
    '传送故障恢复（Esc 校验）',
    '传送异常时用 Esc 校验并重试或跳过本线。',
  ],
  '按键_冲刺': ['冲刺', '默认 Shift'],
  '_全图巡航时长上限(秒)': ['巡航时长上限（秒）', '达到上限后自动结束本轮巡航。'],
  '小地图留图间距(米)': ['小地图留图间距（米）', '巡航按累计移动距离保存小地图原图和玩家坐标，结束后自动复检。默认 50 米。'],
  '航线失败处理': ['航线失败处理', '卡住、定位失锁或升降中断时，默认回起点重试，次数用尽后跳过本线。手动停止或未确认松键时停止巡航。'],
  '单条航线最大重试次数': ['单条航线最大重试次数', '采用起点重跑策略时生效。每轮每条航线独立计数，首次执行不计入。默认 2 次，可填 0～10，0 表示不重试。'],
  '看门狗自恢复次数': ['看门狗自恢复次数', '心跳超时自动重建飞控的上限（0～10）。'],
  '失败截图调试': ['保留失败截图', '异常停机时保留低占用 JPG 截图。'],
  '诊断模式': ['诊断模式', '保存起飞/升降/定位调试图（较占磁盘）。'],
  '超级诊断模式': ['超级诊断模式', '留存关键帧用于 Z 轴与箭头模型采样。'],
  '游戏语言': ['游戏语言', '繁体中文自动转简体匹配界面与地名。'],
  '快速扫描刷新': ['快速扫描刷新', '水平巡航时轮切角色重置扫描冷却。'],
  '快速扫描间隔(秒)': ['快速扫描间隔（秒）', '轮切间隔（默认 4.5s，最低 1.8s）。'],
  '快速扫描角色键': ['快速扫描角色键', '轮切角色按键（如 1,2 或 1,2,3）。'],
}

const OPTION_LABEL_OVERRIDES: Record<string, Record<string, string>> = {
  '截图后端': {
    auto: '自动',
    wgc: 'WGC',
    bitblt: 'PrintWindow',
    gdi: 'PrintWindow',
  },
}
const experimentalCopy: Record<string, string> = {
  '冲刺加速': '历史兼容参数，当前导航不执行冲刺。',
  '冲刺时长(秒)': '历史兼容参数，当前导航不执行冲刺。',
  '冲刺冷却(秒)': '历史兼容参数，当前导航不执行冲刺。',
  '后台运行（实验）': '实验项：仅支持「固定镜头 WASD」（已接入最新 AA 飞控与方案 F 定位），开启后允许游戏在非焦点窗口运行（请勿最小化游戏窗口）。',
  '小地图可信分数': '仅兼容旧定位链，不是推荐导航的定位阈值。',
  '小地图警戒分数': '仅兼容旧定位链，不是推荐导航的定位阈值。',
  '小地图watch融合权重': '仅调整旧定位链的观测融合，推荐导航不使用此权重。',
  '小地图低分连击上限': '仅用于旧定位链的低分处理。',
  '盲推额度倍率': '仅用于兼容链的位置推算。',
  '小地图朝向算法': '用于镜头模式传送落地的朝向先验；巡航中的箭头识别使用独立实现。',
  '战斗目标CNN切片采集': '实验项（默认关闭）：刷闪战斗期间自动截取血条（含丝血）、米字星与蓝色奇波环样本用于后续 CNN 训练，独立于 3D 浮标模型；普通用户请保持关闭。',
}
function presentConfigItem(item: ConfigItem): ConfigItem {
  const copy = productCopy[item.key]
  const labelOverrides = OPTION_LABEL_OVERRIDES[item.key]
  const optionLabels = labelOverrides
    ? { ...(item.option_labels ?? {}), ...labelOverrides }
    : item.option_labels
  const base = optionLabels !== item.option_labels ? { ...item, option_labels: optionLabels } : item
  return copy ? { ...base, label: copy[0], desc: copy[1] }
    : { ...base, desc: experimentalCopy[item.key] ?? '开发参数，通常保持默认；停止巡航后调整。' }
}

export interface SettingsSubgroup {
  title: string
  items: ConfigItem[]
}

export interface SettingsCategory {
  key: string
  title: string
  desc: string
  items: ConfigItem[]
  subgroups?: SettingsSubgroup[]
}

/** 新建展示容器，仅缓存标识复制显示名；配置值与查询缓存中的 schema 均保持原样。 */
export function visibleConfigCategories(
  categories: ConfigSchema['categories'],
  experiments?: ConfigSchema['experiments'],
  experimentalUnlocked = false,
): SettingsCategory[] {
  const items = new Map<string, ConfigItem>()
  for (const category of categories ?? []) {
    for (const item of category.items) {
      const applicability = configApplicability(item)
      if (isConfigVisible(item.key) && !items.has(item.key)) {
        // 已确认不适用的参数不占普通设置；实验页保留入口和消费者说明。
        const presented = presentConfigItem(item)
        items.set(item.key, applicability && applicability.status !== 'applicable'
          ? { ...presented, desc: `${applicabilityLabels[applicability.status]}。${applicability.reason} 消费者：${applicability.consumer}。适用：${applicability.scope}` }
          : presented)
      }
    }
  }

  const experimentalOrder = [...experimentalConfigKeys]
  const experimentalItems = [...items.values()].filter((item) => isExperimentalConfig(item.key) || !productCopy[item.key] ||
    (configApplicability(item) && configApplicability(item)?.status !== 'applicable'))
    .sort((a, b) => {
      const left = experimentalOrder.indexOf(a.key)
      const right = experimentalOrder.indexOf(b.key)
      return (left < 0 ? experimentalOrder.length : left) - (right < 0 ? experimentalOrder.length : right)
    })
  experimentalItems.forEach((item) => items.delete(item.key))
  const result: SettingsCategory[] = settingsGroups.map(({ key, title, desc, subgroups }) => {
    const resolvedSubgroups: SettingsSubgroup[] = subgroups
      .map((sg) => ({
        title: sg.title,
        items: sg.keys.flatMap((itemKey) => {
          const item = items.get(itemKey)
          items.delete(itemKey)
          return item ? [item] : []
        }),
      }))
      .filter((sg) => sg.items.length > 0)
    return {
      key,
      title,
      desc,
      items: resolvedSubgroups.flatMap((sg) => sg.items),
      subgroups: resolvedSubgroups,
    }
  })
  if (experimentalUnlocked) result.push({
    key: 'experimental',
    title: '实验性选项',
    desc: '试验功能与开发参数。通常保持默认，停止巡航后修改，下一轮生效。',
    items: experimentalItems,
  })
  return result.filter((category) => category.items.length > 0 ||
    (category.key === 'experimental' && Boolean(experiments?.modules.length)))
}
