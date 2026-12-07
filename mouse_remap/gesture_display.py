"""ジェスチャーの向きと動作を画面に出す（Windows）。

ジェスチャーボタンを押して動かしている間、カーソルの近くに「↗ 新しいタブ」のように表示する。
離すと、実行した動作を少しのあいだ出してから消える。

- 表示用のウィンドウは、専用のスレッドで作ってメッセージを処理する（常駐のボタン処理を待たせない）
- クリックを素通しし（WS_EX_TRANSPARENT）、アクティブにならない（WS_EX_NOACTIVATE）ので、
  ジェスチャーで送るキー操作は、いま使っているアプリにそのまま届く
"""

from __future__ import annotations

import logging
import sys
import threading
from typing import Optional, Tuple

log = logging.getLogger(__name__)

SHOW_AFTER_RELEASE_MS = 700  # 離したあと表示しておく時間
SAFETY_HIDE_MS = 4000  # 押している間の表示も、離した通知が来なければこの時間で消す
FONT_FACE = "Yu Gothic UI"
ARROW_FONT_FACE = "Segoe UI Symbol"
BACKGROUND = (32, 32, 36)
FOREGROUND = (255, 255, 255)
ALPHA = 230  # 0〜255
PADDING = (18, 10)
CURSOR_GAP = 28  # カーソルの上にあける間隔


def create_display():
    """この OS で使える表示。使えなければ None。"""
    if not sys.platform.startswith("win"):
        return None
    try:
        return WindowsGestureDisplay()
    except Exception as e:
        log.info("ジェスチャーの表示を準備できませんでした（動作には関係ありません）: %s", e)
        return None


class WindowsGestureDisplay:
    WM_SHOW = 0x8000 + 1  # WM_APP + 1

    def __init__(self, timeout: float = 5.0):
        self._lock = threading.Lock()
        self._pending: Optional[Tuple[str, bool]] = None
        self.hwnd = None
        self._error: Optional[BaseException] = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="gesture-display", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError("表示用のウィンドウを作れませんでした（時間切れ）")
        if self._error is not None:
            raise RuntimeError(f"表示用のウィンドウを作れませんでした: {self._error}")

    # --- 常駐のスレッドから呼ぶ ---------------------------------------------------

    def show(self, text: str, final: bool) -> None:
        with self._lock:
            self._pending = (text, final)
        self._user32.PostMessageW(self.hwnd, self.WM_SHOW, 0, 0)

    def hide(self) -> None:
        self.show("", True)

    def close(self) -> None:
        if self.hwnd:
            self._user32.PostMessageW(self.hwnd, 0x0010, 0, 0)  # WM_CLOSE

    # --- 表示用のスレッド ---------------------------------------------------------

    def _run(self) -> None:
        try:
            self._create()
        except BaseException as e:  # noqa: BLE001 - 呼び出し元に伝える
            self._error = e
            self._ready.set()
            return
        self._ready.set()
        msg = self._wt.MSG()
        user32 = self._user32
        while user32.GetMessageW(self._ct.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(self._ct.byref(msg))
            user32.DispatchMessageW(self._ct.byref(msg))

    def _create(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ct, self._wt = ctypes, wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32, self._gdi32 = user32, gdi32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        self._PAINTSTRUCT, self._MONITORINFO = PAINTSTRUCT, MONITORINFO

        H = wintypes.HANDLE
        sigs = {
            user32: {
                "RegisterClassExW": ([ctypes.POINTER(WNDCLASSEXW)], wintypes.ATOM),
                "CreateWindowExW": (
                    [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                     ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID],
                    wintypes.HWND,
                ),
                "DefWindowProcW": ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], LRESULT),
                "GetMessageW": ([ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT], wintypes.BOOL),
                "TranslateMessage": ([ctypes.POINTER(wintypes.MSG)], wintypes.BOOL),
                "DispatchMessageW": ([ctypes.POINTER(wintypes.MSG)], LRESULT),
                "PostMessageW": ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
                "PostQuitMessage": ([ctypes.c_int], None),
                "DestroyWindow": ([wintypes.HWND], wintypes.BOOL),
                "SetLayeredWindowAttributes": ([wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD], wintypes.BOOL),
                "SetWindowPos": (
                    [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT],
                    wintypes.BOOL,
                ),
                "ShowWindow": ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
                "SetTimer": ([wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID], ctypes.c_size_t),
                "KillTimer": ([wintypes.HWND, ctypes.c_size_t], wintypes.BOOL),
                "InvalidateRect": ([wintypes.HWND, wintypes.LPVOID, wintypes.BOOL], wintypes.BOOL),
                "BeginPaint": ([wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)], wintypes.HDC),
                "EndPaint": ([wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)], wintypes.BOOL),
                "GetDC": ([wintypes.HWND], wintypes.HDC),
                "ReleaseDC": ([wintypes.HWND, wintypes.HDC], ctypes.c_int),
                "FillRect": ([wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH], ctypes.c_int),
                "DrawTextW": ([wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT], ctypes.c_int),
                "GetCursorPos": ([ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
                "MonitorFromPoint": ([wintypes.POINT, wintypes.DWORD], H),
                "GetMonitorInfoW": ([H, ctypes.POINTER(MONITORINFO)], wintypes.BOOL),
                "SetWindowRgn": ([wintypes.HWND, H, wintypes.BOOL], ctypes.c_int),
                "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
            },
            gdi32: {
                "CreateSolidBrush": ([wintypes.COLORREF], wintypes.HBRUSH),
                "CreateFontW": (
                    [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD, wintypes.DWORD,
                     wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                     wintypes.LPCWSTR],
                    H,
                ),
                "SelectObject": ([wintypes.HDC, H], H),
                "SetTextColor": ([wintypes.HDC, wintypes.COLORREF], wintypes.COLORREF),
                "SetBkMode": ([wintypes.HDC, ctypes.c_int], ctypes.c_int),
                "CreateRoundRectRgn": ([ctypes.c_int] * 6, H),
                "GetDeviceCaps": ([wintypes.HDC, ctypes.c_int], ctypes.c_int),
            },
            kernel32: {"GetModuleHandleW": ([wintypes.LPCWSTR], wintypes.HMODULE)},
        }
        for dll, funcs in sigs.items():
            for name, (args, res) in funcs.items():
                fn = getattr(dll, name)
                fn.argtypes = args
                fn.restype = res

        # 表示を高 DPI の画面でもぼやけさせない（このスレッドだけ）
        try:
            user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-2))  # DPI_AWARENESS_CONTEXT_SYSTEM_AWARE
        except AttributeError:
            pass

        def rgb(c):
            return c[0] | (c[1] << 8) | (c[2] << 16)

        self._rgb = rgb
        self._brush = gdi32.CreateSolidBrush(rgb(BACKGROUND))
        screen = user32.GetDC(None)
        self._scale = max(1.0, gdi32.GetDeviceCaps(screen, 88) / 96.0)  # LOGPIXELSX
        user32.ReleaseDC(None, screen)

        def font(face: str, size: int, weight: int):
            return gdi32.CreateFontW(-round(size * self._scale), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, face)  # CLEARTYPE

        self._arrow_font = font(ARROW_FONT_FACE, 26, 700)
        self._text_font = font(FONT_FACE, 20, 600)

        self._wndproc = WNDPROC(self._window_proc)  # 参照を持っておく（消えるとクラッシュする）
        hinstance = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinstance
        wc.hbrBackground = self._brush
        wc.lpszClassName = "MouseRemapGestureDisplay"
        if not user32.RegisterClassExW(ctypes.byref(wc)) and ctypes.get_last_error() != 1410:  # 登録済み
            raise ctypes.WinError(ctypes.get_last_error())

        ex_style = 0x00000008 | 0x00000080 | 0x08000000 | 0x00080000 | 0x00000020
        # TOPMOST | TOOLWINDOW（タスクバーに出さない） | NOACTIVATE | LAYERED | TRANSPARENT（クリックを素通し）
        self.hwnd = user32.CreateWindowExW(
            ex_style, "MouseRemapGestureDisplay", "mouse-remap", 0x80000000,  # WS_POPUP
            0, 0, 10, 10, None, None, hinstance, None,
        )
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        user32.SetLayeredWindowAttributes(self.hwnd, 0, ALPHA, 0x2)  # LWA_ALPHA
        self._text = ("", "")

    def _window_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == self.WM_SHOW:
                self._on_show()
                return 0
            if msg == 0x000F:  # WM_PAINT
                self._on_paint()
                return 0
            if msg == 0x0113:  # WM_TIMER
                self._user32.KillTimer(hwnd, 1)
                self._user32.ShowWindow(hwnd, 0)  # SW_HIDE
                return 0
            if msg == 0x0021:  # WM_MOUSEACTIVATE
                return 3  # MA_NOACTIVATE
            if msg == 0x0002:  # WM_DESTROY
                self._user32.PostQuitMessage(0)
                return 0
        except Exception as e:  # ウィンドウの処理で例外を外に出すと落ちるので、ログだけ残す
            log.debug("ジェスチャーの表示でエラー: %s", e)
        return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _split(self, text: str) -> Tuple[str, str]:
        arrow, _, label = text.partition("  ")
        return (arrow, label) if label else ("", text)

    def _on_show(self) -> None:
        with self._lock:
            pending, self._pending = self._pending, None
        if pending is None:
            return
        text, final = pending
        user32, ct, wt = self._user32, self._ct, self._wt
        if not text:
            user32.KillTimer(self.hwnd, 1)
            user32.ShowWindow(self.hwnd, 0)
            return
        self._text = self._split(text)
        width, height, self._arrow_w = self._measure()
        pt = wt.POINT()
        user32.GetCursorPos(ct.byref(pt))
        x = pt.x - width // 2
        y = pt.y - height - round(CURSOR_GAP * self._scale)
        info = self._MONITORINFO()
        info.cbSize = ct.sizeof(self._MONITORINFO)
        monitor = user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
        if monitor and user32.GetMonitorInfoW(monitor, ct.byref(info)):
            work = info.rcWork
            if y < work.top:  # 上に入らなければカーソルの下に出す
                y = pt.y + round(CURSOR_GAP * self._scale)
            x = max(work.left, min(x, work.right - width))
            y = max(work.top, min(y, work.bottom - height))
        radius = round(14 * self._scale)
        rgn = self._gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
        user32.SetWindowRgn(self.hwnd, rgn, True)  # rgn はウィンドウが持つ
        user32.SetWindowPos(self.hwnd, wt.HWND(-1), x, y, width, height, 0x0010 | 0x0040)  # TOPMOST, NOACTIVATE | SHOWWINDOW
        user32.InvalidateRect(self.hwnd, None, True)
        user32.KillTimer(self.hwnd, 1)
        user32.SetTimer(self.hwnd, 1, SHOW_AFTER_RELEASE_MS if final else SAFETY_HIDE_MS, None)

    def _measure(self) -> Tuple[int, int, int]:
        user32, gdi32, ct, wt = self._user32, self._gdi32, self._ct, self._wt
        hdc = user32.GetDC(self.hwnd)
        try:
            sizes = []
            for font, part in ((self._arrow_font, self._text[0]), (self._text_font, self._text[1])):
                if not part:
                    sizes.append((0, 0))
                    continue
                gdi32.SelectObject(hdc, font)
                rect = wt.RECT(0, 0, 0, 0)
                user32.DrawTextW(hdc, part, -1, ct.byref(rect), 0x0400 | 0x0020)  # DT_CALCRECT | DT_SINGLELINE
                sizes.append((rect.right - rect.left, rect.bottom - rect.top))
        finally:
            user32.ReleaseDC(self.hwnd, hdc)
        px, py = round(PADDING[0] * self._scale), round(PADDING[1] * self._scale)
        gap = round(10 * self._scale) if sizes[0][0] and sizes[1][0] else 0
        width = px * 2 + sizes[0][0] + gap + sizes[1][0]
        height = py * 2 + max(sizes[0][1], sizes[1][1])
        return width, height, sizes[0][0] + gap

    def _on_paint(self) -> None:
        user32, gdi32, ct, wt = self._user32, self._gdi32, self._ct, self._wt
        ps = self._PAINTSTRUCT()
        hdc = user32.BeginPaint(self.hwnd, ct.byref(ps))
        try:
            client = wt.RECT(0, 0, 10000, 10000)
            user32.FillRect(hdc, ct.byref(client), self._brush)
            gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
            gdi32.SetTextColor(hdc, self._rgb(FOREGROUND))
            px = round(PADDING[0] * self._scale)
            width, height, _ = self._measure()
            flags = 0x0020 | 0x0004 | 0x0800  # DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX
            if self._text[0]:
                gdi32.SelectObject(hdc, self._arrow_font)
                rect = wt.RECT(px, 0, px + self._arrow_w, height)
                user32.DrawTextW(hdc, self._text[0], -1, ct.byref(rect), flags)
            gdi32.SelectObject(hdc, self._text_font)
            rect = wt.RECT(px + self._arrow_w, 0, width - px + 1, height)
            user32.DrawTextW(hdc, self._text[1], -1, ct.byref(rect), flags)
        finally:
            user32.EndPaint(self.hwnd, ct.byref(ps))

    # --- 確認用 -----------------------------------------------------------------

    def is_visible(self) -> bool:
        return bool(self._user32.IsWindowVisible(self.hwnd))
