"""叠加层前台门控：游戏在前台才显示，切到后台立即隐藏。"""
from src.perception import debug_overlay


def test_foreground_is_target_window(monkeypatch):
    monkeypatch.setattr(debug_overlay, '_find_game_hwnd', lambda: None)
    assert debug_overlay._is_game_window_foreground(100, foreground_hwnd=100) is True


def test_foreground_allows_child_and_same_process_window(monkeypatch):
    monkeypatch.setattr(debug_overlay, '_find_game_hwnd', lambda: None)
    # 子窗口占前台：GetAncestor(GA_ROOT) 与目标窗口同一根
    roots = {200: 200, 300: 200}
    monkeypatch.setattr(debug_overlay, '_window_root', lambda hwnd: roots.get(hwnd, hwnd))
    assert debug_overlay._is_game_window_foreground(200, foreground_hwnd=300) is True
    # 同进程的另一窗口占前台也算游戏在前台
    monkeypatch.setattr(debug_overlay, '_window_process',
                        lambda hwnd: 7 if hwnd in (200, 400) else 8)
    assert debug_overlay._is_game_window_foreground(200, foreground_hwnd=400) is True
    assert debug_overlay._is_game_window_foreground(200, foreground_hwnd=500) is False


def test_foreground_gate_keeps_visible_in_front_and_hides_behind(monkeypatch):
    hidden = []
    hide = lambda hwnd, command: hidden.append((hwnd, command))
    # 前台：允许显示，不调用隐藏
    assert debug_overlay._foreground_allows_overlay(
        1, 123, visible=True, is_foreground=lambda hwnd: True, hide_window=hide) is True
    assert hidden == []
    # 非前台：立即 SW_HIDE
    assert debug_overlay._foreground_allows_overlay(
        1, 123, visible=True, is_foreground=lambda hwnd: False, hide_window=hide) is False
    assert hidden == [(1, debug_overlay._SW_HIDE)]
    # 已经隐藏时不重复调用 ShowWindow
    assert debug_overlay._foreground_allows_overlay(
        1, 123, visible=False, is_foreground=lambda hwnd: False, hide_window=hide) is False
    assert hidden == [(1, debug_overlay._SW_HIDE)]
