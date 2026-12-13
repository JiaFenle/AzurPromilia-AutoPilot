"""按键解析与统一游戏内按键绑定表。"""

from collections.abc import Mapping

# 仅描述通用动作与出厂键的对应关系，不作为用户配置的默认内容写盘。
DEFAULT_COMMON_KEYS = {
    "Interact Key": "f",
    "Backpack Key": "b",
    "Map Key": "m",
    "Jump Key": "space",
}
type_to_key_map = {"common": DEFAULT_COMMON_KEYS}

# 统一的 9 项游戏内可换绑按键：(配置键名, 内部动作ID, 默认键名, 显示名, 说明)
GAME_KEY_SPECS: tuple[tuple[str, str, str, str, str], ...] = (
    ("按键_地图", "map", "m", "地图", "打开/关闭大地图的按键（默认 M）。"),
    ("按键_交互", "interact", "f", "交互 / 合击", "采集交互与战斗失衡合击触发按键（默认 F）。"),
    ("按键_上升", "ascend", "space", "跳跃 / 上升", "陆行跳跃、起飞与飞行上升按键（默认 Space）。"),
    ("按键_下降", "descend", "ctrl", "下降", "飞行下降按键（默认 Ctrl）。"),
    ("按键_坐骑", "mount", "t", "召唤坐骑", "召唤或退出坐骑的按键（默认 T）。"),
    ("按键_星鸣技", "skill_e", "e", "星鸣技", "角色星鸣技按键（默认 E）。"),
    ("按键_星决技", "skill_r", "r", "星决技", "角色星决技 / 大招按键（默认 R）。"),
    ("按键_奇波技能", "skill_q", "q", "奇波技能", "奇波技能按键（默认 Q）。"),
    ("按键_冲刺", "sprint", "shift", "冲刺", "陆行与飞行冲刺按键（默认 Shift）。"),
)

GAME_KEY_DEFAULTS: dict[str, str] = {cfg_k: default_k for cfg_k, _, default_k, _, _ in GAME_KEY_SPECS}
_ACTION_TO_CONFIG_KEY: dict[str, str] = {act: cfg_k for cfg_k, act, _, _, _ in GAME_KEY_SPECS}

_GAME_KEY_ALIASES: dict[str, str] = {
    " ": "space",
    "spacebar": "space",
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "lshift": "shift",
    "rshift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
    "lalt": "alt",
    "ralt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "capslock": "caps_lock",
    "pageup": "page_up",
    "pagedown": "page_down",
    "pgup": "page_up",
    "pgdn": "page_down",
    "ins": "insert",
    "del": "delete",
    "backquote": "`",
    "~": "`",
    "mouse1": "lbutton",
    "mb1": "lbutton",
    "lmb": "lbutton",
    "mouse_left": "lbutton",
    "left_click": "lbutton",
    "左键": "lbutton",
    "鼠标左键": "lbutton",
    "mouse2": "rbutton",
    "mb2": "rbutton",
    "rmb": "rbutton",
    "mouse_right": "rbutton",
    "right_click": "rbutton",
    "右键": "rbutton",
    "鼠标右键": "rbutton",
    "mouse4": "xbutton1",
    "mb4": "xbutton1",
    "x1": "xbutton1",
    "side1": "xbutton1",
    "back": "xbutton1",
    "mouse_back": "xbutton1",
    "侧键1": "xbutton1",
    "鼠标侧键1": "xbutton1",
    "mouse5": "xbutton2",
    "mb5": "xbutton2",
    "x2": "xbutton2",
    "side2": "xbutton2",
    "forward": "xbutton2",
    "mouse_forward": "xbutton2",
    "侧键2": "xbutton2",
    "鼠标侧键2": "xbutton2",
}

_ALLOWED_NAMED_GAME_KEYS = frozenset({
    "space", "ctrl", "shift", "alt", "tab", "caps_lock",
    "insert", "delete", "home", "end", "page_up", "page_down",
    "lbutton", "rbutton", "xbutton1", "xbutton2",
    *(f"f{n}" for n in range(1, 13)),
})
_ALLOWED_PUNCT_GAME_KEYS = frozenset("`-=[]\\;',./")


def normalize_game_key(raw: object, fallback: str = "") -> str:
    """校验并规范化单个游戏内按键（如 'Space' -> 'space', 'Ctrl' -> 'ctrl', 'M' -> 'm', 'Mouse2' -> 'rbutton'）。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if fallback:
            return fallback
        raise ValueError("按键不能为空")
    if not isinstance(raw, str):
        raise ValueError("游戏按键必须是文本")
    key = raw.strip().lower()
    key = _GAME_KEY_ALIASES.get(key, key)
    if key in ("esc", "escape"):
        raise ValueError("Esc 为系统/取消键，不能绑定为游戏动作按键")
    if len(key) == 1 and key.isascii() and (key.isalnum() or key in _ALLOWED_PUNCT_GAME_KEYS):
        return key
    if key in _ALLOWED_NAMED_GAME_KEYS:
        return key
    raise ValueError(f"不支持的游戏按键“{raw}”（可用字母、数字、Space、Ctrl、Shift、Alt、Tab、F1–F12 或鼠标左键/右键/侧键）")


def resolve_game_key(task_or_config: object, config_key: str, default: str | None = None) -> str:
    """从任务对象或配置字典读取实时游戏按键，未设置或无效时回退到默认值。"""
    fb = default if default is not None else GAME_KEY_DEFAULTS.get(config_key, "")
    cfg = task_or_config if isinstance(task_or_config, Mapping) else getattr(task_or_config, "config", None)
    if not isinstance(cfg, Mapping):
        return fb
    raw = cfg.get(config_key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return fb
    try:
        return normalize_game_key(raw, fb)
    except ValueError:
        return fb


def get_game_keys(task_or_config: object) -> dict[str, str]:
    """返回 {action_id: key} 实时映射表（map/interact/ascend/descend/mount/skill_e/skill_r/skill_q/sprint）。"""
    return {act: resolve_game_key(task_or_config, cfg_k, default_k) for cfg_k, act, default_k, _, _ in GAME_KEY_SPECS}


class KeyConfigManager:
    """轻量映射视图：使用时读取配置，保留配置对象的后续修改。"""

    def __init__(self, key_config: Mapping | None = None):
        self.key_config = key_config if key_config is not None else {}

    def resolve_key(self, key: str, key_type: str = "common") -> str:
        group = type_to_key_map.get(key_type, {})
        action = next((action for action, default in group.items() if default == key), None)
        return key if action is None else self.key_config.get(action, key)
