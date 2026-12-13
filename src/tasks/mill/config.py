"""磨坊生产配置与产物定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# 磨坊 7 种产物：(内部键, 显示名, 多语言匹配正则)
PRODUCTS: tuple[tuple[str, str, str], ...] = (
    ("product_salt", "盐", r"(?i)(?:盐|鹽|salt|塩|소금|sal)"),
    ("product_wheat_flour", "金麦面粉", r"(?i)(?:金麦面粉|金麥麵粉|(?:gold(?:en)?)?wheatflour|金麦粉|金小麦粉|금밀가루|harinadetrigo)"),
    ("product_moon_potato", "新月薯泥", r"(?i)(?:新月薯泥|newmoonpotatopuree|moonpotatopuree|新月マッシュポテト|초승달감자퓨레|pur[eé]depatatalunanueva)"),
    ("product_wolf_pepper", "狼椒粉", r"(?i)(?:狼椒粉|wolfpepperfiber|wolfpepperpowder|ウルフレッドペッパー|울프페퍼가루|polvodepimientalobo)"),
    ("product_tomato_sauce", "红茄酱", r"(?i)(?:红茄酱|紅茄醬|tomatosauce|トマトソース|토마토소스|salsadetomate)"),
    ("product_corn_flour", "玉米粉", r"(?i)(?:玉米粉|cornflour|cornmeal|コーンフラワー|옥수수가루|harinadema[ií]z)"),
    ("product_pie_flour", "派派粉", r"(?i)(?:派派粉|paipaiflour|pieflour|パイパイ粉|파이파이가루|harinapaipai)"),
)

# 默认轮转排产顺序（不含盐）
DEFAULT_PRODUCT_ORDER: tuple[str, ...] = tuple(
    key for key, _, _ in PRODUCTS if key != "product_salt"
)


@dataclass
class MillConfig:
    """磨坊自动排产配置。"""

    products: list[str] = field(default_factory=lambda: list(DEFAULT_PRODUCT_ORDER))
    prefer_high_quality: bool = False
    loop_enabled: bool = False
    loop_interval_sec: float = 0.0
    skip_on_recipe_error: bool = True
    window_title_keywords: tuple[str, ...] = ("AzurPromilia", "蓝色星原")
    templates_dir: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent / "templates"
    )
