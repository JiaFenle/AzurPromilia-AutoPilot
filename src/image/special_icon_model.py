"""特殊奇波识别模型切换状态；实验模型 IR 缺失时回退现有模型。

只 stat 模型文件，不加载权重、不初始化推理。
"""
from __future__ import annotations

from pathlib import Path

PREFERENCE_KEY = 'special_icon_model'
EXISTING = 'existing'
EXPERIMENTAL = 'experimental'
EXPERIMENTAL_INT8 = 'experimental_int8'
PROFILE_V1 = 'profile_v1'
IDS = (EXISTING, EXPERIMENTAL, EXPERIMENTAL_INT8, PROFILE_V1)
EXISTING_WEIGHTS = 'assets/map/special_kibo_cnn.npz'
EXPERIMENTAL_MODEL = 'assets/map/special_kibo_cnn_v2.xml'
EXPERIMENTAL_WEIGHTS = 'assets/map/special_kibo_cnn_v2.bin'
EXPERIMENTAL_INT8_MODEL = 'assets/map/special_kibo_cnn_v2_int8.xml'
EXPERIMENTAL_INT8_WEIGHTS = 'assets/map/special_kibo_cnn_v2_int8.bin'
PROFILE_V1_FILE = 'assets/map/discovery_profile_v1.bin'
# 实验模型推理管线已接入（src/perception/minimap_icon_v2.py），ready 反映文件就绪。
ADAPTER_READY = True

_DETAILS = {
    EXISTING: '12,028 参数 · 46KB',
    EXPERIMENTAL: '21,443,847 参数 · 82MB · 多尺度',
    EXPERIMENTAL_INT8: '21,443,847 参数 · 约21MB · 多尺度',
    PROFILE_V1: '7.6KB 特征模板 · 双尺度全屏 · 三重门控',
}
_LABELS = {
    EXISTING: '现有模型',
    EXPERIMENTAL: '新训练模型',
    EXPERIMENTAL_INT8: 'INT8 量化版',
    PROFILE_V1: '轻量精准',
}
_MODELS = {
    EXPERIMENTAL: (EXPERIMENTAL_MODEL, EXPERIMENTAL_WEIGHTS),
    EXPERIMENTAL_INT8: (EXPERIMENTAL_INT8_MODEL, EXPERIMENTAL_INT8_WEIGHTS),
    PROFILE_V1: (PROFILE_V1_FILE, PROFILE_V1_FILE),
}
_FALLBACK_REASON = '实验模型尚未就绪，当前回退现有模型'
_NOT_READY_REASON = '模型文件或推理管线未就绪'


def _ready(roots, model_id, existing_ready):
    if model_id == EXISTING:
        return existing_ready
    model, weights = _MODELS[model_id]
    return any((base / model).is_file() and (base / weights).is_file()
               for base in roots) and ADAPTER_READY


def model_status(root, selected, *, program_root=None):
    """返回模型选项与当前生效模型；只 stat 文件，不加载权重。

    ``root`` 是数据根；``program_root`` 是打包后的程序资源根（_internal），
    可选。检测器会先找数据根、再找程序资源根，因此两处任一满足即视为可用；
    实验模型要求 XML/BIN 位于同一根下，和实际加载路径保持一致。
    """
    roots = [Path(root)]
    if program_root is not None:
        program = Path(program_root)
        if program not in roots:
            roots.append(program)
    if selected not in IDS:
        selected = PROFILE_V1
    existing_ready = any((base / EXISTING_WEIGHTS).is_file() for base in roots)
    ready = {model_id: _ready(roots, model_id, existing_ready) for model_id in IDS}
    reasons = {
        model_id: '' if ready[model_id] else
        ('现有模型权重缺失' if model_id == EXISTING else _NOT_READY_REASON)
        for model_id in IDS
    }
    options = [
        {'id': model_id, 'label': _LABELS[model_id], 'experimental': model_id != EXISTING,
         'ready': ready[model_id], 'detail': _DETAILS[model_id], 'reason': reasons[model_id]}
        for model_id in IDS
    ]
    # 只有所选实验模型文件确实就绪且推理管线已接入时才真正生效；否则明确回退。
    effective = selected if selected != EXISTING and ready[selected] else EXISTING
    return {'selected': selected, 'effective': effective, 'options': options,
            'reason': (_FALLBACK_REASON
                       if selected != EXISTING and effective != selected else '')}