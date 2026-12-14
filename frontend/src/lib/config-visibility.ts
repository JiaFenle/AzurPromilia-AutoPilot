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

/** 设置页独立的信息架构：将高频相关项按子分区合并，减少左侧导航碎片。 */
export const settingsGroups: readonly {
  key: string
  title: string
  desc: string
  subgroups: readonly SettingsSubgroupDef[]
}[] = [
  {
    key: 'flight',
    title: '飞行与控制',
    desc: '统一管理起飞动作、速度刹车与镜头转向手感。',
    subgroups: [
      {
        title: '起飞与动作',
        keys: [
          '起飞方式',
          '直线冲刺加速（实验）',
          '3D地形防触底抬升',
          '避障后重校准Z',
          'F替代键',
          '停键点按S刹车',
          '飞行速度(单位)',
          '地面速度(单位)',
          '刹车点按时长(秒)',
        ],
      },
      {
        title: '转向与过点',
        keys: [
          '镜头转向灵敏度(像素/度)',
          '镜头转向反向',
          '终点允许小地图确认',
          '镜头弧线过点',
          '镜头灵敏度在线标定',
          '镜头转向死区(度)',
          '镜头单次转向上限(像素)',
        ],
      },
    ],
  },
  {
    key: 'patrol',
    title: '巡航与定位',
    desc: '配置快速扫描切人刷新及小地图/大地图定位复核。',
    subgroups: [
      {
        title: '快速扫描',
        keys: ['快速扫描刷新', '快速扫描间隔(秒)', '快速扫描角色键'],
      },
      {
        title: '定位与复核',
        keys: ['游戏语言', '小地图图标遮挡掩膜', '大地图校准间隔(秒)'],
      },
    ],
  },
  {
    key: 'keybindings',
    title: '按键绑定',
    desc: '设置任务启停和调试叠加层快捷键，并按你的游戏习惯自定义各项动作按键。',
    subgroups: [
      {
        title: '任务与调试快捷键',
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
    ],
  },
  {
    key: 'safety',
    title: '安全与诊断',
    desc: '设置截图方式、巡航保护与排查调试开关。',
    subgroups: [
      {
        title: '运行保护',
        keys: ['截图后端', '游戏内巡航HUD', '游戏排除第一颗物理核心', '游戏进程优先级', '_全图巡航时长上限(秒)', '航线失败处理', '看门狗自恢复次数'],
      },
      {
        title: '调试与排查',
        keys: ['识别框叠加显示', '失败截图调试', '诊断模式'],
      },
    ],
  },
  {
    key: 'error-control',
    title: '报错控制',
    desc: '设置部分传送故障的恢复校验。',
    subgroups: [{ title: '传送故障恢复', keys: [ESC_RECOVERY_CONFIG_KEY, ESC_BYPASS_CONFIG_KEY] }],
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

// 普通页仅使用经核对的短文案，不透传后端开发说明；未知参数统一收进实验区。
const productCopy: Record<string, [string, string]> = {
  '游戏进程优先级': [
    '游戏进程优先级（实验）',
    '仅真实模式生效，可独立于绑核使用。游戏重启后自动应用。选择「保持原设置」或正常退出 APAP 时恢复原优先级。提高优先级可能影响其他程序的响应。',
  ],
  '游戏排除第一颗物理核心': [
    '游戏排除第一颗物理核心（实验）',
    '仅真实模式生效。游戏重启后自动重新应用，关闭开关或正常退出 APAP 时恢复原设置。若手动调整过亲和性，将保留你的改动。',
  ],
  '识别框叠加显示': ['识别框叠加显示', '排查用（默认关闭）：开启后在游戏画面顶层以透明鼠标穿透红框实时标注小地图与3D浮标命中位置及置信度（已排除截屏、不污染识别与训练图），并在发现截图预览同步叠加命中框。'],
  '起飞方式': ['起飞方式', '连续跳跃（2次短按空格+1次0.5秒长按空格，默认）或长按跳跃（长按空格）。'],
  'F替代键': ['F替代键', '录制采集路线时替代 F 键的触发按键（默认 i）。按 F 或此键都会录为按 F 采集动作，方便不消耗采集物反复测试。'],
  '避障后重校准Z': ['避障后重校准Z', '默认关闭：平时巡航零开销，仅在触发撞墙/原地卡死避障时，自动小幅拉升退避并在附近可靠平地临时插追踪小旗，通过极速小旗模板+局部 OCR 测距反解真实高度 Z，自动升降修正高度并删除临时标记后继续巡航。'],
  '陆行镜头灵敏度自校准': ['陆行镜头灵敏度自校准', '实验项（默认关闭）：开启后陆行边走边转时根据小地图箭头实际转角在线微调镜头像素/度灵敏度。'],
  '直线冲刺加速（实验）': ['直线 Shift 冲刺', '默认关闭：纯水平安全直线路段（无需升降、已对准且距下一航点≥55m）按 6 秒冷却自动点按 Shift 冲刺，独立异步触发不卡 1/2/3 切人。'],
  '飞行速度(单位)': ['飞行速度', '设置巡航使用的参考速度，下一轮生效。'],
  '地面速度(单位)': ['地面参考速度', '手飞录制和回放的地面水平速度。0 表示未知，不使用飞行速度代替。'],
  '停键点按S刹车': ['停止前进后刹车', '松开前进键后短按后退，帮助减速。'],
  '刹车点按时长(秒)': ['刹车时长（秒）', '设置后退键的短按时间。'],
  '镜头转向灵敏度(像素/度)': ['镜头转向灵敏度', '设置镜头转向幅度与角度的换算。'],
  '镜头转向反向': ['镜头反向转向', '镜头实际方向相反时启用。'],
  '镜头灵敏度在线标定': ['自动校准镜头灵敏度', '运行时根据有效观测校准转向灵敏度。'],
  '镜头转向死区(度)': ['转向容差（度）', '方向误差在此范围内时不调整镜头。'],
  '镜头单次转向上限(像素)': ['单次转向上限', '限制一次镜头转向的幅度。'],
  '终点允许小地图确认': ['小地图确认终点', '允许用通过检查的小地图定位确认终点。'],
  '镜头弧线过点': ['平滑通过航点', '调整相邻航段的镜头衔接。'],
  'B实测航迹镜头纠正': ['实测航迹镜头纠正', '根据稳定的实际航迹纠正镜头偏差。'],
  '小地图图标遮挡掩膜': ['小地图图标遮挡掩膜', '按当前巡航地图保存，默认关闭。开启后会在小地图定位时过滤高亮图标，但可能误遮水域地形。不影响奇波蛋识别。'],
  '大地图校准间隔(秒)': ['大地图复核间隔（秒）', '设置需要复核时的大地图检查间隔。'],
  '_特殊巡航校准间隔秒': ['特殊巡航复核间隔（秒）', '设置特殊巡航的位置复核间隔。'],
  '米↔单位换算': ['距离单位换算', '设置地图单位与米的换算关系。'],
  '_速度增益(实测)': ['速度换算校正', '调整实测速度的换算比例。'],
  '速度采样间隔(秒)': ['速度采样间隔（秒）', '设置速度读数的采样间隔。'],
  '饱食度采样间隔(秒)': ['饱食度采样间隔（秒）', '设置饱食度读数的采样间隔。'],
  'TP落地朝向覆盖': ['传送落地朝向', '管理已保存的传送点朝向校准数据。'],
  '固定镜头标识': ['定位缓存标识', '用于区分已有定位校准缓存。'],
  '巡航测试按键时长(秒)': ['校准动作时长（秒）', '设置校准动作的持续时间。'],
  '截图后端': ['截图后端', '选择前台截图方式，停止巡航后修改。'],
  '游戏内巡航HUD': ['游戏内巡航HUD', '在游戏上方显示巡航进度与状态。'],
  '急停热键': ['停止任务快捷键', '全局紧急停止快捷键。无论焦点是否在游戏内，按下立即停止任务并释放所有按键（留空 = 关闭）。'],
  '启动热键': ['开始任务快捷键', '全局开始任务快捷键。空闲状态下按下直接启动当前已选线路/任务（留空 = 关闭，建议设为空闲功能键如 F7）。'],
  '按键_地图': ['地图', '打开或关闭大地图的游戏按键（默认 M）。'],
  '调试叠加层热键': ['调试叠加层快捷键', '默认未绑定，请手动设置。游戏在前台时，依次切换轻度调试、完整性能监控和关闭。留空禁用。'],
  '按键_交互': ['交互 / 星鸣合击', '采集交互与战斗星鸣合击触发按键（默认 F）。'],
  '按键_上升': ['跳跃 / 上升', '陆行跳跃、起飞与飞行上升按键（默认 Space）。'],
  '按键_下降': ['下降', '飞行下降按键（默认 Ctrl）。'],
  '按键_坐骑': ['召唤坐骑', '召唤或退出坐骑的按键（默认 T）。'],
  '按键_星鸣技': ['星鸣技', '角色星鸣技按键（默认 E）。'],
  '按键_星决技': ['星决技', '角色星决技 / 大招按键（默认 R）。'],
  '按键_奇波技能': ['奇波技能', '奇波技能按键（默认 Q）。'],
  [ESC_BYPASS_CONFIG_KEY]: [
    ESC_BYPASS_CONFIG_KEY,
    '默认关闭。需先开启上方的传送故障恢复。Esc 校验未通过时，出发失败仍先重试一次，再失败跳过本线。落点未确认则直接跳过。输入异常仍会停机。',
  ],
  [ESC_RECOVERY_CONFIG_KEY]: [
    '传送故障恢复（Esc 校验）',
    '默认关闭，按原流程处理报错。开启后，适用于允许跳线的已保存航线。' +
      'Esc 校验通过后，点击传送前失败会先重试本线一次。点击传送后落点无法确认则跳过本线，并实测下一条的落点。',
  ],
  '按键_冲刺': ['冲刺', '陆行与飞行冲刺按键（默认 Shift）。'],
  '_全图巡航时长上限(秒)': ['巡航时长上限（秒）', '达到上限后结束本轮巡航。'],
  '航线失败处理': ['航线失败处理', '航线遇卡住、定位失锁或看门狗中断时的自动恢复策略组合（默认：先原地接回续飞，再失败则跳过本线继续下一条）。'],
  '看门狗自恢复次数': ['看门狗自恢复次数', '单条航线内允许看门狗心跳超时后自动重建飞控并继续的次数上限（0~10，默认 4；超出后转交「航线失败处理」）。'],
  '失败截图调试': ['保留失败截图', '发生失败或异常停机时以低占用 JPG 格式保留截图，便于核查。'],
  '诊断模式': ['诊断模式', '开启后保存起飞、升降、重锚、小地图 ROI 和候选过程调试图；默认关闭以节省磁盘空间。'],
  '超级诊断模式': ['超级诊断模式', '开启后通过 WGC 在 TP 结束、起飞前后、航点到达、边飞边调起止、原地升降起止及异常瞬间留存关键帧截图，用于 Z 轴校准与箭头 CNN 采样。'],
  '游戏语言': ['游戏语言', '选择游戏客户端语言。繁体中文时，OCR 结果先转简体再匹配界面与地名，无需改动其他设置；命令行 --game-locale 优先于此处。'],
  '快速扫描刷新': ['快速扫描刷新（v77）', '纯水平巡航期间按间隔轮切角色（1/2/3）重置 15s 扫描 CD，将有效走廊半宽拉宽至 75~80m；升降期间自动挂起，不打断边飞边调。'],
  '快速扫描间隔(秒)': ['快速扫描间隔（秒）', '轮切角色刷新扫描的间隔（默认 4.5s，最低 1.8s，避开 1.5s 切人 CD 并为黄色光圈留足散开识别窗口）。'],
  '快速扫描角色键': ['快速扫描角色键', '轮切的角色按键列表（默认 1,2，可填 1,2,3）。'],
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
  return copy ? { ...item, label: copy[0], desc: copy[1] }
    : { ...item, desc: experimentalCopy[item.key] ?? '开发参数，通常保持默认；停止巡航后调整。' }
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
