"""BWIKI 像素风奇波帧动画目录拉取、多异色变体解析、本地缓存与内置预设管理。"""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
_BWIKI_LIST_URL = 'https://wiki.biligame.com/ap/%E5%A5%87%E6%B3%A2%E4%B8%80%E8%A7%88'
_BWIKI_API_URL = 'https://wiki.biligame.com/ap/api.php'
_PET_ID_RE = re.compile(r'^(?:morph_|ys\d*)?\d{4,8}\Z')
_SPRITE_NAME_RE = re.compile(r'^Tex_icon_pet_(ys)?(\d{4,10})_sprite\.png\Z', re.I)
_PNG_SIG = b'\x89PNG\r\n\x1a\n'
_CATALOG_TTL_S = 3600.0
_LOCK = threading.RLock()
_CATALOG_CACHE: dict[str, object] = {'at': 0.0, 'items': None}
_URL_CACHE: dict[str, str] = {}

BUILTIN_PRESETS: tuple[dict[str, object], ...] = (
    {
        'id': '500185',
        'no': 171,
        'name': '森彩灵蝶',
        'frames': 8,
        'width': 768,
        'height': 96,
        'builtin': True,
        'remote_url': 'https://patchwiki.biligame.com/images/ap/6/60/3ao4ipwrb75swos35mr51iuo5htqye1.png',
        'variants': [
            {'id': '500185', 'label': '原色', 'frames': 8, 'sprite_url': '/api/kibo-cursors/sprite/500185'},
            {'id': 'ys500185', 'label': '异色1', 'frames': 8, 'sprite_url': '/api/kibo-cursors/sprite/ys500185'},
            {'id': 'ys2500185', 'label': '异色2', 'frames': 8, 'sprite_url': '/api/kibo-cursors/sprite/ys2500185'},
            {'id': 'ys3500185', 'label': '异色3', 'frames': 8, 'sprite_url': '/api/kibo-cursors/sprite/ys3500185'},
        ],
    },
    {
        'id': '500360',
        'no': 175,
        'name': '怯影之翼',
        'frames': 8,
        'width': 768,
        'height': 96,
        'builtin': True,
        'remote_url': 'https://patchwiki.biligame.com/images/ap/2/23/mcx1soh1pm8d6qu52sxv9gm1a25n9u1.png',
        'variants': [
            {'id': '500360', 'label': '原色', 'frames': 8, 'sprite_url': '/api/kibo-cursors/sprite/500360'},
            {'id': 'ys500360', 'label': '异色', 'frames': 8, 'sprite_url': '/api/kibo-cursors/sprite/ys500360'},
        ],
    },
)

BUILTIN_IDS = frozenset(str(item['id']) for item in BUILTIN_PRESETS)
for _item in BUILTIN_PRESETS:
    _URL_CACHE[str(_item['id'])] = str(_item['remote_url'])


def is_valid_cursor_id(value: object) -> bool:
    return isinstance(value, str) and (value == 'default' or _PET_ID_RE.fullmatch(value) is not None)


def _http_get_bytes(url: str, *, timeout: float = 18.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            'User-Agent': _UA,
            'Accept-Encoding': 'gzip',
            'Referer': 'https://wiki.biligame.com/ap/',
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get('Content-Encoding', '').lower() == 'gzip':
            raw = gzip.decompress(raw)
        return raw


def _http_get_text(url: str, *, timeout: float = 18.0) -> str:
    return _http_get_bytes(url, timeout=timeout).decode('utf-8', errors='replace')


def _query_all_sprites(known_base_ids: set[str] | None = None) -> dict[str, dict[str, dict[str, object]]]:
    """通过 BWIKI allimages 接口一次性拉取全部原色与多款异色精灵图。"""
    grouped: dict[str, dict[str, dict[str, object]]] = {}
    cont: dict[str, str] = {}
    known = known_base_ids or set()
    for _ in range(12):
        params = {
            'action': 'query',
            'list': 'allimages',
            'aiprefix': 'Tex_icon_pet_',
            'ailimit': '500',
            'format': 'json',
            **cont,
        }
        data = json.loads(_http_get_text(_BWIKI_API_URL + '?' + urllib.parse.urlencode(params), timeout=18.0))
        for im in data.get('query', {}).get('allimages') or []:
            fname = str(im.get('name') or '')
            m = _SPRITE_NAME_RE.fullmatch(fname)
            if not m:
                continue
            ys_flag, digits = m.group(1), m.group(2)
            if not ys_flag:
                ys_num, base_id = '', digits
            elif digits in known:
                ys_num, base_id = '', digits
            else:
                ys_num, base_id = '', ''
                for prefix_len in (1, 2):
                    if len(digits) > prefix_len and digits[prefix_len:] in known:
                        ys_num, base_id = digits[:prefix_len], digits[prefix_len:]
                        break
                if not base_id:
                    ys_num, base_id = (digits[:-6], digits[-6:]) if len(digits) > 6 else ('', digits)
            full_id = f'ys{ys_num}{base_id}' if ys_flag else base_id
            w = int(im.get('width') or 768)
            h = int(im.get('height') or 96)
            url = str(im.get('url') or '')
            if not url:
                continue
            _URL_CACHE[full_id] = url
            grouped.setdefault(base_id, {})[full_id] = {
                'id': full_id,
                'shiny': bool(ys_flag),
                'shiny_order': 0 if not ys_flag else (1 if ys_num == '' else int(ys_num)),
                'remote_url': url,
                'width': w,
                'height': h,
                'frames': max(1, round(w / max(1, h))),
            }
        if 'continue' in data and isinstance(data['continue'], dict):
            cont = {k: str(v) for k, v in data['continue'].items()}
        else:
            break
    return grouped


def _query_single_sprite_url(pet_id: str) -> str | None:
    url = _BWIKI_API_URL + '?' + urllib.parse.urlencode({
        'action': 'query',
        'titles': f'File:Tex_icon_pet_{pet_id}_sprite.png',
        'prop': 'imageinfo',
        'iiprop': 'url|size',
        'format': 'json',
    })
    payload = json.loads(_http_get_text(url, timeout=18.0))
    for page in (payload.get('query', {}).get('pages') or {}).values():
        infos = page.get('imageinfo') or []
        if infos and infos[0].get('url'):
            return str(infos[0]['url'])
    return None


def _cache_dir(root: Path) -> Path:
    return Path(root).resolve() / 'cache' / 'kibo_cursors'


def _atomic_write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.kibo-cur-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(raw)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def fetch_bwiki_catalog(root: Path, *, force: bool = False) -> dict[str, object]:
    """拉取 BWIKI 奇波一览并解析全部原色与多款异色像素帧动画。"""
    now = time.monotonic()
    with _LOCK:
        cached_items = _CATALOG_CACHE.get('items')
        if not force and isinstance(cached_items, list) and (now - float(_CATALOG_CACHE.get('at') or 0.0)) < _CATALOG_TTL_S:
            return {'ok': True, 'items': cached_items, 'cached': True, 'source': 'memory'}

    cache_file = _cache_dir(root) / 'catalog_v3.json'
    try:
        html = _http_get_text(_BWIKI_LIST_URL, timeout=20.0)
        cards = re.findall(
            r'Tex_icon_pet_(\d+)\.png.*?<span class="kibo-name">([^<]+)</span>\s*<span class="kibo-number">NO\.(\d+[A-Za-z]*)</span>',
            html,
            re.S | re.I,
        )
        seen: dict[str, tuple[int, str, int | str, str, str]] = {}
        for pet_id, name, no_str in cards:
            if pet_id not in seen:
                m_no = re.fullmatch(r'(\d+)([A-Za-z]*)', no_str.strip())
                no_num = int(m_no.group(1)) if m_no else 0
                no_sfx = m_no.group(2).upper() if m_no else ''
                no_val: int | str = f'{no_num}{no_sfx}' if no_sfx else no_num
                seen[pet_id] = (no_num, no_sfx, no_val, name.strip(), pet_id)
        ordered = sorted(seen.values(), key=lambda x: (x[0], x[1], x[4]))
        grouped = _query_all_sprites(set(seen.keys()))

        items: list[dict[str, object]] = []
        for _no_num, _no_sfx, no, name, pid in ordered:
            var_map = grouped.get(pid)
            if not var_map or pid not in var_map:
                continue
            base_meta = var_map[pid]
            shinies = sorted(
                (v for v in var_map.values() if v['shiny']),
                key=lambda v: int(v['shiny_order']),
            )
            variants: list[dict[str, object]] = [{
                'id': pid,
                'label': '原色',
                'frames': int(base_meta['frames']),
                'sprite_url': f'/api/kibo-cursors/sprite/{pid}',
            }]
            for idx, sv in enumerate(shinies, 1):
                sv_id = str(sv['id'])
                variants.append({
                    'id': sv_id,
                    'label': '异色' if len(shinies) == 1 else f'异色{idx}',
                    'frames': int(sv['frames']),
                    'sprite_url': f'/api/kibo-cursors/sprite/{sv_id}',
                })
            items.append({
                'id': pid,
                'no': no,
                'name': name,
                'frames': int(base_meta['frames']),
                'width': int(base_meta['width']),
                'height': int(base_meta['height']),
                'builtin': pid in BUILTIN_IDS,
                'sprite_url': f'/api/kibo-cursors/sprite/{pid}',
                'variants': variants,
            })

        if items:
            with _LOCK:
                _CATALOG_CACHE['at'] = time.monotonic()
                _CATALOG_CACHE['items'] = items
            try:
                _atomic_write(cache_file, json.dumps({'items': items, 'urls': _URL_CACHE}, ensure_ascii=False).encode('utf-8'))
            except OSError:
                pass
            return {'ok': True, 'items': items, 'cached': False, 'source': 'bwiki'}
    except Exception as exc:
        err = str(exc)
    else:
        err = 'BWIKI 目录解析为空'

    if cache_file.is_file():
        try:
            saved = json.loads(cache_file.read_text(encoding='utf-8'))
            saved_items = saved.get('items')
            if isinstance(saved_items, list) and saved_items:
                for k, v in (saved.get('urls') or {}).items():
                    if isinstance(k, str) and isinstance(v, str):
                        _URL_CACHE.setdefault(k, v)
                return {'ok': True, 'items': saved_items, 'cached': True, 'source': 'disk', 'warning': err}
        except Exception:
            pass

    fallback = [
        {
            'id': str(p['id']),
            'no': int(p['no']),
            'name': str(p['name']),
            'frames': int(p['frames']),
            'width': int(p['width']),
            'height': int(p['height']),
            'builtin': True,
            'sprite_url': f"/api/kibo-cursors/sprite/{p['id']}",
            'variants': list(p['variants']),
        }
        for p in BUILTIN_PRESETS
    ]
    return {'ok': False, 'error': f'拉取 BWIKI 奇波动画失败：{err}', 'items': fallback, 'source': 'builtin'}


def get_sprite_png(root: Path, resources: Path | None, pet_id: str) -> bytes | None:
    """获取指定奇波（含多款异色）像素帧动画 PNG 字节。"""
    pid = str(pet_id or '').strip().lower()
    if not _PET_ID_RE.fullmatch(pid):
        return None

    # 1. 内置随包资源（兼容源码运行与 PyInstaller 冻结包）
    candidates: list[Path] = []
    if resources is not None:
        candidates.append(Path(resources).resolve() / 'assets' / 'map' / 'kibo_cursors' / f'{pid}.png')
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.append(Path(meipass).resolve() / 'assets' / 'map' / 'kibo_cursors' / f'{pid}.png')
    candidates.append(Path(__file__).resolve().parents[1] / 'assets' / 'map' / 'kibo_cursors' / f'{pid}.png')
    candidates.append(Path(root).resolve() / 'assets' / 'map' / 'kibo_cursors' / f'{pid}.png')
    for path in candidates:
        if path.is_file() and path.stat().st_size > 32:
            return path.read_bytes()

    # 2. 本地磁盘缓存
    cached_path = _cache_dir(root) / f'{pid}.png'
    if cached_path.is_file() and cached_path.stat().st_size > 32:
        return cached_path.read_bytes()

    # 3. 实时从 BWIKI 解析并下载
    remote_url = _URL_CACHE.get(pid)
    if not remote_url:
        try:
            remote_url = _query_single_sprite_url(pid)
            if remote_url:
                _URL_CACHE[pid] = remote_url
        except Exception:
            return None
    if not remote_url:
        return None
    try:
        raw = _http_get_bytes(remote_url, timeout=18.0)
        if not raw.startswith(_PNG_SIG):
            return None
        try:
            _atomic_write(cached_path, raw)
        except OSError:
            pass
        return raw
    except Exception:
        return None
