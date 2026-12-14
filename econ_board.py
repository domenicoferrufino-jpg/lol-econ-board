# -*- coding: utf-8 -*-
"""
LOL 局内对位经济看板 v1.2
数据源：Riot 官方 Live Client Data API（https://127.0.0.1:2999/liveclientdata/allgamedata）

v1.1
- 一键复制：点按钮 或 游戏内按 Ctrl+Alt+C，把当前经济形势压成一句能发队友的话
- 只写剪贴板，不自动发送

v1.2
- 敌方闪现追踪：Alt+1~5 或点行，记录对面谁交了闪，300 秒倒计时
- 复制文本带上闪现剩余，团战前一并说清
- 闪现 CD 可选 300 / 255 / 250（星界洞悉）
"""
import ctypes
from ctypes import wintypes
import json
import os
import queue
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import messagebox
import urllib.request

HERE = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) \
    else os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "config.json")
_BASE = HERE                     # 运行期数据目录（config / boot.log / 缓存都在这）
CACHE_DIR = os.path.join(HERE, "cache")
ITEM_CACHE = os.path.join(CACHE_DIR, "item_price.json")

API = "https://127.0.0.1:2999/liveclientdata/allgamedata"

APP_NAME = "对位经济看板"
APP_VER = "6.38"
BUILD_ID = "LF-20261212-H3T7"   # 唯一构建标识：复制文本、右键菜单、配置文件三处会带它

KEY_BG = "#0b0b0f"      # 透明键色：这个颜色会被 Windows 抠成全透明
DRAG_BG = "#12131a"     # 拖动条色：故意跟键色差一丁点，不被抠掉 → 能接收鼠标
SOLID_BG = "#0d1117"    # 实色背景（透明不生效时用）
BG = KEY_BG
BG2 = KEY_BG
LINE = "#242c38"
FG = "#e6edf3"
GREEN = "#3fb950"
RED = "#f85149"
DIM = "#8b949e"
ACCENT = "#58a6ff"
WARN = "#d29922"
MUTE = "#484f58"

POS_LABEL = {"TOP": "上", "JUNGLE": "野", "MIDDLE": "中",
             "BOTTOM": "下", "UTILITY": "辅"}
POS_ORDER = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]

# Alt + 1..5 -> 对应位置
FLASH_KEYS = {0x31: "TOP", 0x32: "JUNGLE", 0x33: "MIDDLE",
              0x34: "BOTTOM", 0x35: "UTILITY"}
VK_MENU = 0x12
VK_SHIFT = 0x10
VK_CONTROL = 0x11

DEFAULT_CONF = {"x": 1200, "y": 120, "alpha": 0.96, "sim": False,
                "locked": False, "flash_cd": 300, "through": False,
                "auto_through": False, "chat_ocr": True, "voice": True}

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# 64 位下必须声明句柄返回类型，否则被截断成 32 位，GlobalLock 会失败
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.restype = ctypes.c_int
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
user32.OpenClipboard.restype = ctypes.c_int
user32.OpenClipboard.argtypes = [ctypes.c_void_p]

# 拖动/定位用到的几个 API，必须声明 argtypes，
# 否则 64 位下 HWND 指针被当成 32 位 c_int，SetWindowPos 会静默失败。
user32.GetWindowRect.argtypes = [ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.wintypes.RECT)]
user32.GetWindowRect.restype = ctypes.c_bool
user32.GetCursorPos.argtypes = [ctypes.POINTER(ctypes.wintypes.POINT)]
user32.GetCursorPos.restype = ctypes.c_bool
user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowPos.restype = ctypes.c_bool
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.CloseClipboard.restype = ctypes.c_int
user32.SetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]


GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020

# ---- 全局热键（RegisterHotKey 方案）----
# 系统把 WM_HOTKEY 直接投到注册它的线程队列，不经过"读键盘状态"这一步，
# 所以进程完整性级别低也能收到游戏在前台时按的键。
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
HK_F7 = 0xB001
HK_F6 = 0xB002
HK_F8 = 0xB006
HK_CA_X = 0xB003
HK_CA_M = 0xB004
HK_CA_V = 0xB005

user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int,
                                  ctypes.c_uint, ctypes.c_uint]
user32.RegisterHotKey.restype = ctypes.c_bool
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = ctypes.c_bool
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
user32.PeekMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t


def set_click_through(hwnd, enable):
    """开/关鼠标穿透：开启后窗口不接收鼠标消息，点击直接落到下面的游戏里。"""
    if not hwnd:
        return False
    try:
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if enable:
            style |= WS_EX_TRANSPARENT | WS_EX_LAYERED
        else:
            style = (style | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        return True
    except Exception:
        return False


# ── 低级键盘钩子（第二道保险）───────────────
# RegisterHotKey 有时会被别的软件抢注、或者被系统中途注销（用久了会碰到）。
# WH_KEYBOARD_LL 是全局钩子，物理按键一定过它，不需要注入、不需要高权限，
# 也不需要窗口在前台。两道一起上，谁活着算谁的。
WH_KEYBOARD_LL = 14
LLKHF_INJECTED = 0x10


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                     wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                  wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.UnhookWindowsHookEx.restype = ctypes.c_bool



# ── 往游戏里"打字" ─────────────────────────────────────────────
# 英雄联盟的游戏内聊天框禁用了 Ctrl+V（clipboard restrictions），
# 只能逐个字符模拟键盘输入。用 KEYEVENTF_UNICODE，中文也能进。
class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_uint), ("time", ctypes.c_uint),
                ("dwExtraInfo", ctypes.c_void_p)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint), ("u", _U)]


user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(_INPUT), ctypes.c_int]
try:
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_bool
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.GetDpiForWindow.restype = ctypes.c_uint
except Exception:
    pass
user32.SendInput.restype = ctypes.c_uint


def safe_tmp_dir():
    """挑一个临时目录。优先纯 ASCII 路径 —— PowerShell 读中文路径容易出岔子。"""
    cands = []
    pd = os.environ.get("ProgramData") or r"C:\ProgramData"
    cands.append(os.path.join(pd, "EconBoard"))
    cands.append(tempfile.gettempdir())
    for d in cands:
        try:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, "_probe.tmp")
            with open(probe, "w") as f:
                f.write("x")
            os.remove(probe)
            return d
        except Exception:
            continue
    return tempfile.gettempdir()


def get_cursor_pos():
    """返回鼠标当前屏幕坐标 (x, y)。"""
    pt = ctypes.wintypes.POINT()
    try:
        user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)
    except Exception:
        return 0, 0


# ---------- 队伍聊天 OCR（Windows 自带 OCR 引擎，零外部依赖） ----------
OCR_PS = r'''
$ErrorActionPreference = "Stop"
try {
  [Console]::InputEncoding = [System.Text.Encoding]::UTF8
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
} catch { }
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) {
  $t = $asTaskGeneric.MakeGenericMethod($type).Invoke($null, @($op))
  $t.Wait(-1) | Out-Null
  $t.Result
}
$engine = $null
try {
  $lang = New-Object Windows.Globalization.Language "zh-Hans-CN"
  $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
  if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
} catch { $engine = $null }
if (-not $engine) { Write-Output "__NOENGINE__"; exit }
Write-Output "__READY__"
while ($true) {
  $line = [Console]::ReadLine()
  if ($null -eq $line) { break }
  $line = $line.Trim()
  if ($line -eq "QUIT") { break }
  try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($line)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $arr = New-Object System.Collections.ArrayList
    foreach ($l in $res.Lines) { [void]$arr.Add($l.Text) }
    $outPath = [System.IO.Path]::Combine([System.IO.Path]::GetDirectoryName($line), "econ_ocr_out.txt")
    [System.IO.File]::WriteAllLines($outPath, $arr, (New-Object System.Text.UTF8Encoding($false)))
    $stream.Dispose()
    Write-Output "__OK__"
  } catch {
    $m = $_.Exception.Message
    $e2 = $_.Exception.InnerException
    while ($e2) { $m = $m + " << " + $e2.Message; $e2 = $e2.InnerException }
    Write-Output ("__ERR__ " + $m)
  }
  Write-Output "__END__"
}
'''


class ChatOCR:
    """进程内 RapidOCR（onnxruntime + PP-OCRv6 small 模型）。

    为什么不用 Windows 自带的 Windows.Media.Ocr：实测它对 LOL 聊天框
    那行带描边的彩色细体字**完全读不出**（原图 / 放大 / 灰度反色 /
    二值化反色 / 提亮部，六种预处理全部零行）。RapidOCR 同一张图十行
    全对。代价是单帧 3.5 秒、模型占 84 MB，已经打包进 exe。
    """

    def __init__(self):
        self.eng = None
        self.ok = False
        self.err = ""
        self._lock = threading.Lock()

    def start(self):
        try:
            from rapidocr import RapidOCR
            self.eng = RapidOCR()
            self.ok = True
        except Exception as e:
            self.err = str(e)[:300]
            self.ok = False
        return self.ok

    def read(self, png_path):
        """返回识别出的文字行（从上到下）；引擎不可用返回 None。"""
        if not self.ok or self.eng is None:
            return None
        try:
            with self._lock:
                r = self.eng(png_path)
            txts = getattr(r, "txts", None)
            if not txts:
                return []
            return [t.strip() for t in txts if t and t.strip()]
        except Exception as e:
            self.err = str(e)[:300]
            return []

    def stop(self):
        self.eng = None
        self.ok = False

CHAT_TIME_RE = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})")
CHAT_SPELLS = ("闪现", "点亮", "净蚀", "净化", "治疗", "屏障", "点燃",
               "虚弱", "疾跑", "传送", "惩戒", "标记")
# 游戏里点技能图标发的 ping 常见措辞。它们本身不含英雄名，提名字时要先剥掉。
CHAT_USED = ( "使用了", "已使用", "已用掉", "已用", "已交", "已就绪", "已冷却",
             "刚刚使用", "刚刚", "已经使用", "已经")


def _strip_words(s):
    """把「已使用闪现R」这类措辞剥干净，只留英雄名。"""
    for w in CHAT_USED + CHAT_SPELLS:
        s = s.replace(w, "|")
    s = re.sub(r"[-—–一_－~·、,，。.!！?？:：]+", "|", s)
    return [p.strip() for p in s.split("|") if p.strip()]


def parse_chat_ping(line):
    """从一行聊天文本里判断是不是技能 ping。

    返回 ("flash"|"ult", 名字候选列表) 或 None。
    名字列表**可能为空** —— 玩家只报了「已使用R」没点名，由调用方决定归谁。

    支持这几种真实格式：
        XX（亚索）: 熔岩巨兽 - 闪现          ← 点敌方技能栏（标准）
        XX（亚索）: 熔岩巨兽 已使用 闪现      ← 新版措辞
        XX（亚索）: 已使用 闪现              ← 只报技能不点名
        XX（亚索）: 熔岩巨兽 - R
        XX（亚索）: 已使用 R
        XX（亚索）: 闪现已就绪

    注意格式：「善良的小姨子（残月之肃）: 熔岩巨兽 闪现」
    - 冒号前 = 谁发的 ping（发言人 + 他自己玩的英雄，括号里）
    - 冒号后 = 被 ping 的英雄
    以前整行都拿去匹配，结果总是匹配到发言人自己，必须只取冒号后面。
    """
    if not line:
        return None
    t = re.sub(r"\s+", "", line)
    if len(t) < 3:
        return None

    # 先把行首的时间戳剥掉，再找「发言人: 内容」那个冒号。
    # 不剥的话，第一个冒号是时间里的「12:34」，会把整行切成 head="[12" / body="34]发言人（英雄）:内容"，
    # 结果发言人自己的英雄被当成第一个名字候选，永远匹配到发 ping 的人身上 ——
    # 这是「报告的位置总是错的那条路」的真正原因。
    t = re.sub(r"^[\[【(（]?\d{1,2}\s*[:：]\s*\d{1,2}[\]】)）]?", "", t)

    m_sep = re.search(r"[:：]", t)
    if m_sep:
        head, body = t[:m_sep.start()], t[m_sep.end():]
    else:
        head, body = "", t
    body = CHAT_TIME_RE.sub("", body).strip("[]【】/／")
    # 「熔岩巨兽（电脑）」里的「（电脑）」是训练模式/人机给 AI 加的后缀，不是英雄名，
    # 不剥掉的话「电脑」会排到熔岩巨兽前面，模糊匹配可能认到别的位置去。
    body = re.sub(r"[（(]\s*(电脑|机器人|bot|Bot|BOT)\s*[）)]", "", body)
    if not body:
        body = head

    has_used = any(w in body for w in CHAT_USED)
    hit_flash = any(w in body for w in CHAT_SPELLS)

    n_r = len(re.findall(r"[Rr]", body))
    hit_ult = False
    if 1 <= n_r <= 2:
        # 「- R」结尾 / 「已使用R」/ 正文最后一个字符就是 R
        if (bool(re.search(r"[\-—–一_－~_]\s*[Rr]", body))
                or bool(re.search(r"[Rr]\s*[\-—–一_－~_]", body))
                or has_used
                or bool(re.search(r"(?:^|[^A-Za-z])[Rr][。.!！?？]?$", body))):
            hit_ult = True
    if not hit_flash and not hit_ult:
        return None

    # 「刀锋舞者R」这种 Tab 面板点出来的短写法，名字后面直接跟个 R，
    # 不剥掉的话名字会变成「刀锋舞者R」，一个英雄都匹配不上。
    m_tailR = re.match(r"^(.{2,20}?)[Rr]$", body)
    if m_tailR:
        body = m_tailR.group(1)

    # 「XX使用了R - 先锋之刃」：破折号后面是技能名，不能当英雄名拿去匹配位置。
    m_skill = re.match(
        r"^(.{2,20}?)(?:已使用|使用了|已用掉|已交|刚刚使用|已经使用|已用|已经|刚刚)?"
        r"\s*[Rr]\s*[\-—–一_－~_].*$", body)
    if m_skill:
        body = m_skill.group(1)

    names = []
    # ① 正文里的括号（「熔岩巨兽（电脑）」这种）
    names.extend(re.findall(r"[（(]([^）)]{1,16})[）)]", body))
    # ② 正文剥掉措辞后剩下的片段
    for seg in _strip_words(body):
        if len(seg) >= 2 and not seg.isdigit():
            names.append(seg)
    # ③ 正文里一个名字都没有 → 退回冒号前发 ping 的那个人。
    #    「善良的小姨子（残月之肃）」括号里是英雄、「熔岩巨兽（电脑）」括号里是后缀，
    #    两种都可能，所以括号内外全塞进去，让 _match_chat_pos 自己去对。
    if not names and head:
        names.extend(re.findall(r"[（(]([^）)]{1,16})[）)]", head))
        bare = re.sub(r"[（(][^）)]{1,16}[）)]", "", head).strip()
        if len(bare) >= 2:
            names.append(bare)

    seen, out = set(), []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return ("flash" if hit_flash else "ult", out)


def set_clipboard_text(text):
    """写剪贴板。**同时塞 CF_UNICODETEXT 和 CF_TEXT 两种格式。**

    之前只写 CF_UNICODETEXT(13)，游戏里 Ctrl+V 出来是空的 ——
    LOL 的聊天框是老代码，很多版本只认 ANSI 的 CF_TEXT(1)。
    中文用 GBK 编码塞进 CF_TEXT，现代程序照旧读 Unicode 那份，两边都不吃亏。
    """
    CF_TEXT = 1
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    opened = False
    ok_any = False
    try:
        for _ in range(8):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.05)
        if not opened:
            return False
        user32.EmptyClipboard()

        def _put(fmt, data):
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h:
                return False
            p = kernel32.GlobalLock(h)
            if not p:
                return False
            ctypes.memmove(p, data, len(data))
            kernel32.GlobalUnlock(h)
            return bool(user32.SetClipboardData(fmt, h))

        ok_any |= _put(CF_UNICODETEXT, text.encode("utf-16-le") + b"\x00\x00")
        for enc in ("gbk", "utf-8", "latin-1"):
            try:
                ok_any |= _put(CF_TEXT, text.encode(enc) + b"\x00")
                break
            except Exception:
                continue
        return ok_any
    except Exception:
        return False
    finally:
        if opened:
            try:
                user32.CloseClipboard()
            except Exception:
                pass


_SCREEN_PX = None


def screen_px():
    """真实**物理**像素尺寸，给 ImageGrab 用。

    坑：本程序 DPI-unaware（没声明 DPI 感知），所以 GetSystemMetrics(0/1)
    返回的是虚拟化后的**逻辑**尺寸（2560×1600 的屏报成 1707×1067）。
    而 ImageGrab.grab 的 bbox 要的是**物理**像素 —— 两者差 1.5 倍，
    按逻辑尺寸算出来的聊天区会整体偏到左上角，OCR 读到的全是桌面图标。
    这里直接从一张全屏截图量真实像素，只量一次。
    """
    global _SCREEN_PX
    if _SCREEN_PX is None:
        try:
            from PIL import ImageGrab
            _SCREEN_PX = ImageGrab.grab().size
        except Exception:
            u = ctypes.WinDLL("user32")
            _SCREEN_PX = (u.GetSystemMetrics(0), u.GetSystemMetrics(1))
    return _SCREEN_PX


def _is_admin():
    """当前进程是不是管理员。不是的话游戏根本收不到我们的按键。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _clip_fmt_names():
    """剪贴板里现在有哪些格式 —— 排查「Ctrl+V 没反应」用。"""
    out = []
    try:
        if not user32.OpenClipboard(None):
            return ["（剪贴板被占用）"]
        try:
            fmt = 0
            while True:
                fmt = user32.EnumClipboardFormats(fmt)
                if not fmt:
                    break
                out.append(str(fmt))
        finally:
            user32.CloseClipboard()
    except Exception:
        pass
    return out or ["（空）"]


def load_conf():
    try:
        with open(CONF, "r", encoding="utf-8-sig") as f:
            c = json.load(f)
        for k, v in DEFAULT_CONF.items():
            c.setdefault(k, v)
        return c
    except Exception:
        return dict(DEFAULT_CONF)


def _err(tag, e):
    try:
        with open(os.path.join(os.environ.get("TEMP") or "C:\\", "econ_err.log"), "a",
                  encoding="utf-8") as fe:
            fe.write("%s %s %r\n" % (time.strftime("%H:%M:%S"), tag, e))
    except Exception:
        pass


def _dlog(msg):
    """拖动/守位打点，写 %TEMP%\\econ_drag.log。排查"拖不动"时看这个。"""
    try:
        with open(os.path.join(os.environ.get("TEMP") or "C:\\", "econ_drag.log"), "a",
                  encoding="utf-8") as fd:
            fd.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def save_conf(c):
    try:
        with open(CONF, "w", encoding="utf-8") as f:
            json.dump(c, f)
    except Exception as e:
        _err("save_conf CONF=" + CONF, e)


def make_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


_LOCAL_OPENER = None


def _opener():
    """永远不走代理：本机 127.0.0.1:2999 是 Riot 客户端开的 HTTPS 端点，
    一旦被系统/环境变量里的 HTTP 代理接管就连不上（Clash 关掉时代理端口是死的）。
    """
    global _LOCAL_OPENER
    if _LOCAL_OPENER is None:
        h = urllib.request.ProxyHandler({})
        ctx = make_ctx()
        _LOCAL_OPENER = urllib.request.build_opener(
            h, urllib.request.HTTPSHandler(context=ctx))
    return _LOCAL_OPENER


def get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "lol-econ-board"})
    with _opener().open(req, timeout=timeout) as r:
        return r.read()


def load_item_prices():
    # 优先用打包进来的离线表：现场下载在部分网络下会失败，导致所有装备价值为 0
    base = globals().get("_BASE") or HERE
    for cand in (os.path.join(base, "item_prices.json"), ITEM_CACHE):
        try:
            if os.path.exists(cand):
                with open(cand, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if d:
                    return d
        except Exception:
            pass
    if os.path.exists(ITEM_CACHE):
        try:
            with open(ITEM_CACHE, "r", encoding="utf-8") as f:
                d = json.load(f)
            if d:
                return d
        except Exception:
            pass
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        ver = json.loads(get("https://ddragon.leagueoflegends.com/api/versions.json"))[0]
        raw = json.loads(get(
            f"https://ddragon.leagueoflegends.com/cdn/{ver}/data/zh_CN/item.json", 20))
        prices = {}
        for iid, it in raw.get("data", {}).items():
            try:
                prices[str(iid)] = int(it.get("gold", {}).get("total", 0))
            except Exception:
                prices[str(iid)] = 0
        with open(ITEM_CACHE, "w", encoding="utf-8") as f:
            json.dump(prices, f, ensure_ascii=False)
        return prices
    except Exception:
        return {}


_live_err_logged = [False]


def fetch_live(timeout=0.6):
    global _live_err_logged
    try:
        return json.loads(get(API, timeout))
    except Exception as e:
        if not _live_err_logged[0]:
            _live_err_logged[0] = True
            _err("fetch_live " + API, e)
        return None


# ---------- 装备技能急速（技能急速直接作用于大招 CD） ----------
ITEM_HASTE = {}
HASte_FALLBACK = {
    # 离线兜底：抓不到 ddragon 时至少这些常见件是对的
    "3158": 10, "3117": 0, "3078": 15, "6655": 10, "4628": 25,
    "3020": 10, "3047": 0, "3172": 0, "3089": 0, "3157": 15,
    "3031": 0, "3508": 0, "6672": 15, "6692": 15, "3036": 0,
}


def _load_item_haste():
    """优先读随包分发的 item_haste.json，其次读缓存，最后用兜底表。"""
    global ITEM_HASTE
    cands = [os.path.join(_BASE, "item_haste.json"),
             os.path.join(CACHE_DIR, "item_haste.json")]
    for p in cands:
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d:
                ITEM_HASTE = {str(k): int(v) for k, v in d.items()}
                return len(ITEM_HASTE)
        except Exception:
            continue
    ITEM_HASTE = dict(HASte_FALLBACK)
    return len(ITEM_HASTE)


def player_haste(p):
    """该玩家身上装备提供的技能急速合计。"""
    if not ITEM_HASTE:
        return 0
    h = 0
    for it in (p.get("items") or []):
        h += ITEM_HASTE.get(str(it.get("itemID", "")), 0)
    return h


def cd_with_haste(base, haste):
    """Riot 的公式：实际 CD = 基础 CD × 100 / (100 + 技能急速)。"""
    try:
        base = float(base)
        haste = max(0.0, float(haste or 0))
    except Exception:
        return base
    return base * 100.0 / (100.0 + haste)


def player_total(p, prices):
    """只算已买装备的买入价合计。

    口径必须两边一致：currentGold 只有 activePlayer 有，敌人永远是 0，
    把自己那份零钱算进来会让对比偏向我方，所以干脆都不算。
    """
    if not prices:
        return 0
    inv = 0
    for it in (p.get("items") or []):
        inv += prices.get(str(it.get("itemID", "")), 0)
    return inv


def fmt(n):
    return f"{n:,}"


def mmss(sec):
    sec = int(max(0, sec))
    return f"{sec // 60}:{sec % 60:02d}"


# ---------- 语音播报 ----------
if getattr(sys, "frozen", False):
    _BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
else:
    _BASE = os.path.dirname(os.path.abspath(__file__))
VOICE_DIR = os.path.join(_BASE, "voice")

# ---------- 大招 CD 表 ----------
ULT_CD = {}


def _load_ult_cd():
    global ULT_CD
    try:
        with open(os.path.join(_BASE, "ult_cd.json"), "r", encoding="utf-8") as f:
            ULT_CD = json.load(f)
    except Exception:
        ULT_CD = {}


_load_ult_cd()


def ult_cd_for(champ, level, haste=0):
    """按英雄 + 等级 + 技能急速给出大招 CD（秒）。等级不够就返回 0。

    以前这里是死表：亚索 80 秒就永远 80 秒，对面出再多急速也不动。
    现在过一遍 cd_with_haste()，和游戏里实际冷却一致。
    """
    cds = ULT_CD.get(champ) or [90, 90, 90]
    if level < 6:
        return 0
    idx = 0 if level < 11 else (1 if level < 16 else 2)
    return cd_with_haste(cds[min(idx, len(cds) - 1)], haste)


_audio_q = queue.Queue(maxsize=6)


def _audio_worker():
    try:
        import winsound
    except Exception:
        return
    while True:
        path = _audio_q.get()
        if path is None:
            return
        try:
            winsound.PlaySound(path, winsound.SND_FILENAME)
        except Exception:
            pass


threading.Thread(target=_audio_worker, daemon=True).start()


def say(name):
    """把一个播报片段排队播放。不存在就静默跳过。"""
    p = os.path.join(VOICE_DIR, name + ".wav")
    if not os.path.exists(p):
        return
    try:
        _audio_q.put_nowait(p)
    except Exception:
        pass



def build_chat_text(d, gtime, total, flash_left=None):
    """把当前形势压成一句话，能直接粘进队伍聊天。

    控制在 60 字以内 —— LOL 聊天框一行放得下，队友扫一眼就懂。
    """
    parts = []
    sign = "+" if total >= 0 else "-"
    parts.append(f"[{gtime}] 经济{sign}{abs(total)}")

    diffs = {p: a - b for p, (a, b) in d.items()}
    if diffs:
        lane = " ".join(
            f"{POS_LABEL[p]}{'+' if diffs[p] >= 0 else '-'}{abs(diffs[p])}"
            for p in POS_ORDER if p in diffs
        )
        parts.append(lane)

    if total >= 1500:
        parts.append("可以打")
    elif total <= -1500:
        parts.append("别接团")
    else:
        parts.append("稳住发育")

    # 闪现：只报还在转的，快好的排前面（最有用）
    if flash_left:
        live = [(pos, s) for pos, s in flash_left.items() if s > 0]
        live.sort(key=lambda x: x[1])
        if live:
            tail = " ".join(f"{POS_LABEL[p]}闪{mmss(s)}" for p, s in live[:1])
            parts.append("| " + tail)

    return " ".join(parts)


class Board(tk.Tk):
    def __init__(self):
        super().__init__()
        self.conf = load_conf()
        self.transparent = bool(self.conf.get("transparent", False))
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        # 透明键色：背景被 Windows 抠成全透明，只留文字和细线
        # 注意 alpha 必须 < 1.0，否则 Windows 不启用分层窗口，抠色失效
        a = min(float(self.conf["alpha"]), 0.96)
        if self.transparent:
            a = 0.72          # 半透明背景：能看见游戏，也能拖能点
        self.attributes("-alpha", a)
        self.configure(bg=BG)
        self.update_idletasks()

        self.simulate = self.conf["sim"]
        self.locked = self.conf["locked"]
        self.flash_cd = int(self.conf.get("flash_cd", 300))
        self._drag = (0, 0)
        self.prices = {}
        self.rows = {}
        self.flash_lbl = {}
        self.flash_exp = {pos: 0.0 for pos in POS_ORDER}
        self.cur_data = {}
        self.enemy_players = []
        try:
            _load_item_haste()
        except Exception:
            pass
        self.cur_time = "00:00"
        self.cur_total = 0
        self.cur_cs = 0
        self._prev_key = False
        self._prev_flash = {pos: False for pos in POS_ORDER}
        self.voice_on = bool(self.conf.get("voice", True))
        self._said = set()
        self._t0 = time.time()
        self._flash_prev = {pos: 0.0 for pos in POS_ORDER}
        self.ult_lbl = {}
        self.ult_exp = {pos: 0.0 for pos in POS_ORDER}
        self._ult_prev = {pos: 0.0 for pos in POS_ORDER}
        self._prev_ult = {pos: False for pos in POS_ORDER}
        self._window = None
        self._prev_mute = False
        # 穿透状态不跨会话保留：上次开了忘记关，这次就点不到按钮也拖不动
        self.through = False
        self.conf["through"] = False
        self.conf.setdefault("auto_through", True)
        self._through_locked = False
        self._hover_until = 0.0
        self._prev_f6 = False
        self._prev_f7 = False
        self._hidden = False
        self._hwnd = 0
        self._drag = None
        self._drag_job = None
        self.raw_data = None
        self._debug_dumped = False
        self._hk_q = queue.Queue()
        self._hk_last = {}
        self._hk_count = 0
        self.chat_ocr = None
        self._chat_last = 0.0
        self._chat_seen = set()
        self._chat_shot = os.path.join(safe_tmp_dir(), "econ_chat.png")
        self._chat_box = self.conf.get("chat_box") or [0.03, 0.52, 0.33, 0.26]

        try:
            with open(os.path.join(os.environ.get("TEMP") or "C:\\", "econ_boot1.log"), "a",
                      encoding="utf-8") as _f1:
                _f1.write("%s BEFORE_PRICES\n" % time.strftime("%H:%M:%S"))
        except Exception:
            pass
        self._load_prices_async()
        try:
            with open(os.path.join(os.environ.get("TEMP") or "C:\\", "econ_boot1.log"), "a",
                      encoding="utf-8") as _f1:
                _f1.write("%s BEFORE_BUILD\n" % time.strftime("%H:%M:%S"))
        except Exception:
            pass
        self._build()
        try:
            with open(os.path.join(os.environ.get("TEMP") or "C:\\", "econ_boot1.log"), "a",
                      encoding="utf-8") as _f1:
                _f1.write("%s AFTER_BUILD\n" % time.strftime("%H:%M:%S"))
        except Exception:
            pass
        self._restore_geometry()
        try:
            with open(os.path.join(os.environ.get("TEMP") or "C:\\", "econ_boot1.log"), "a",
                      encoding="utf-8") as _f1:
                _f1.write("%s AFTER_GEOM\n" % time.strftime("%H:%M:%S"))
        except Exception:
            pass
        try:
            g = getattr(self, "_boot_geo", None)
            with open(os.path.join(_BASE, "boot.log"), "a", encoding="utf-8") as f:
                f.write("%s ver=%s build=%s HERE=%s conf=(%s,%s) win=(%s,%s) "
                        "screen=%sx%s dpi=%s through=%s auto=%s\n"
                        % (time.strftime("%H:%M:%S"), APP_VER, BUILD_ID, _BASE,
                           self.conf.get("x"), self.conf.get("y"),
                           self.winfo_x(), self.winfo_y(),
                           self.winfo_screenwidth(), self.winfo_screenheight(),
                           g, self.through, self.conf.get("auto_through")))
        except Exception as e:
            _err("boot.log BASE=" + _BASE, e)
        # 先解析句柄，再连续钉位置：Tk 在 overrideredirect 下会在 mainloop 前几秒
        # 反复把自己的 (0,0) 默认几何写回窗口，只钉两次必被打回左上角。
        self.after(150, self._resolve_hwnd)
        for _d in (200, 600, 1000, 1500, 2200, 3000, 4000, 5500, 7500):
            self.after(_d, self._pin_pos)
        self._keep_job = self.after(900, self._keep_loop)
        self._auto_job = self.after(300, self._auto_loop)
        self._tick()
        self._poll_hotkey()

    def _keep_loop(self):
        """长期守位：Tk 在 overrideredirect 下会隔一段时间把自己的 (0,0) 默认几何
        写回窗口（实测启动 8 秒后就跑到 3,-1，config 却还是对的）。钉 9 次不够，
        必须一直看着。拖动中不插手，否则会和 _drag_tick 抢方向盘。"""
        try:
            if self._drag is None and getattr(self, "_drag_pending", None) is None:
                self._pin_pos()
        except Exception:
            pass
        self._keep_job = self.after(900, self._keep_loop)

    # ---------- 配置 ----------
    def _top_hwnd(self):
        """TkTopLevel 句柄：TkChild 的父窗口，屏幕坐标。见 _resolve_hwnd 的说明。"""
        try:
            wid = self.winfo_id()
            return int(user32.GetParent(wid) or wid)
        except Exception:
            return 0

    def _resolve_hwnd(self):
        """拿到真正的顶层窗口句柄，后面做穿透/显隐/移动都靠它。

        不能用 wm_frame()：在 overrideredirect 的 Toplevel 上它返回一个空壳，
        GetWindowRect 读出来永远是 (0,0,0,0)，SetWindowPos 移不动任何东西。
        也不能用 winfo_id()：那是 TkChild（内层子窗口），对它 SetWindowPos
        用的是"相对父窗口客户区"的坐标，父窗口会被推到屏幕左上角外面去。
        正确做法是 GetParent(winfo_id()) —— 那是 TkTopLevel，屏幕坐标。
        """
        try:
            wid = self.winfo_id()
            parent = user32.GetParent(wid)
            # 只认真正的父窗口（TkTopLevel）。拿不到父窗口就说明 Tk 还没建完，
            # 这时候把 TkChild 当成顶层句柄会害死后面所有 SetWindowPos：
            # 对子窗口 SetWindowPos 用的是"相对父窗口"的坐标，父窗口会被推到
            # 屏幕左上角外面去（实测 (-11,3)）。
            self._hwnd = int(parent) if parent else 0
        except Exception:
            self._hwnd = 0
        if self.through:
            set_click_through(self._hwnd, True)
            self._flash_msg("穿透 开")

    def _api_diag_lines(self):
        """把接口返回的结构摘要出来，方便远端排查字段差异。"""
        d = self.raw_data or {}
        if not d:
            return []
        try:
            keys = ", ".join(list(d.keys())[:8]) or "无"
            players = d.get("allPlayers") or []
            first = players[0] if players else {}
            pos = first.get("position") if isinstance(first, dict) else None
            team = first.get("team") if isinstance(first, dict) else None
            gt = (d.get("gameData") or {}).get("gameTime")
            return [
                f"API 顶层 {keys}",
                f"玩家数 {len(players)}   首个 position={pos!r} team={team!r}",
                f"gameTime={gt!r}",
            ]
        except Exception as e:
            return [f"结构摘要失败 {e}"]

    def _show_diag(self):
        """弹一个窗口，把排查要用的几个数全列出来。"""
        try:
            r = wintypes.RECT()
            user32.GetWindowRect(self._hwnd, ctypes.byref(r))
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            sw = user32.GetSystemMetrics(0)
            sh = user32.GetSystemMetrics(1)
            lines = [
                f"版本     v{APP_VER}  ({BUILD_ID})",
                f"窗口句柄 {self._hwnd}",
                f"窗口位置 ({r.left}, {r.top})  尺寸 {r.right - r.left}×{r.bottom - r.top}",
                f"鼠标位置 ({pt.x}, {pt.y})",
                f"系统报告屏幕 {sw}×{sh}",
                f"透明模式 {'开' if self.transparent else '关'}",
                f"鼠标穿透 {'开（F7 关掉它）' if self.through else '关'}",
                f"位置锁定 {'是' if self.locked else '否'}",
                f"数据源   {'演示' if self.simulate else 'Riot 本地接口'}",
                f"游戏连接 {'已连上' if self.cur_data else '未连（没开游戏/不在对局里）'}",
                f"管理员权限 {'有（按键能进游戏）' if _is_admin() else '没有（按键进不了游戏，右键以管理员身份运行）'}",
                "注入通道：已移除（游戏不接受合成按键）",
                f"聊天识别区 {self._chat_box}",
                f"剪贴板格式 {', '.join(_clip_fmt_names())}",
                *self._api_diag_lines(),
            ]
        except Exception as e:
            lines = [f"读取失败：{e}"]
        win = tk.Toplevel(self)
        win.title("诊断")
        win.configure(bg=BG)
        win.attributes("-topmost", True)
        win.geometry("+%d+%d" % (200, 200))
        tk.Label(win, text="诊断信息（截图发我）", bg=BG, fg=ACCENT,
                 font=("Microsoft YaHei", 11, "bold")).pack(pady=(10, 6))
        for t in lines:
            tk.Label(win, text=t, bg=BG, fg=FG, anchor="w",
                     font=("Microsoft YaHei", 9)).pack(fill="x", padx=14, pady=1)
        tk.Button(win, text="关闭", command=win.destroy,
                  bg="#30363d", fg=FG, relief="flat").pack(pady=10)

    def _log_copy(self, kind, ok, n, text):
        """把每次复制/打字的真实结果写进 copy.log，方便远端排查。"""
        try:
            path = os.path.join(_BASE, "copy.log")
            with open(path, "a", encoding="utf-8") as f:
                f.write("%s %-5s ok=%s len=%d %r\n"
                        % (time.strftime("%H:%M:%S"), kind, ok, n, text[:80]))
        except Exception:
            pass

    def _copy_chat(self):
        text = build_chat_text(self.cur_data, self.cur_time,
                               self.cur_total, self.flash_left())

        ok = set_clipboard_text(text)
        try:
            with open(os.path.join(_BASE, "copy.log"), "a",
                      encoding="utf-8") as f:
                f.write("%s ok=%s len=%d %r\n" % (
                    time.strftime("%H:%M:%S"), ok, len(text), text))
        except Exception:
            pass
        if ok:
            self.copy_btn.config(text="已复制 ✓  去游戏按 Enter 粘贴",
                                 bg="#238636", fg="#ffffff")
            self.msg_lbl.config(text="剪贴板已写入", fg=GREEN)
        else:
            self.copy_btn.config(text="复制失败", bg="#8b1a1a", fg="#ffffff")
            self.msg_lbl.config(text="写剪贴板失败，见 copy.log", fg=RED)
        self.after(2600, self._copy_reset)

    def _flash_msg(self, msg, hold=1400):
        self.msg_lbl.config(text=msg, fg=GREEN)
        self.copy_btn.config(bg="#238636")
        self.after(hold, self._flash_reset)

    def _copy_reset(self):
        try:
            self.copy_btn.config(text="复制到聊天", bg="#21262d", fg=FG)
            self.msg_lbl.config(text="Ctrl 闪 · Ctrl+Shift 大 · F6 隐", fg=MUTE)
        except Exception:
            pass

    def _flash_reset(self):
        self.msg_lbl.config(text="Ctrl 闪 · Ctrl+Shift 大 · F6 隐", fg=MUTE)
        self.copy_btn.config(bg="#21262d")

    # ---------- 交互 ----------
    def _start_drag(self, e):
        """全走 Win32 物理坐标（GetCursorPos + SetWindowPos），绕开 Tk 的
        x_root/winfo_x 在 DPI 缩放下的单位不一致问题。

        鼠标一旦移出窗口，Tk 就收不到 <B1-Motion> 了（透明背景更是如此），
        所以不依赖事件：按下后开一个 15ms 的轮询，自己读鼠标位置 + 查左键状态。
        """
        if self.locked:
            _dlog("start_drag 被 locked 拦下")
            return
        h = self._hwnd or self._top_hwnd() or self.winfo_id()
        self._hwnd = h
        if not h:
            _dlog("start_drag 拿不到句柄")
            return
        # 按下这一刻先把穿透关掉，否则后续的 SetWindowPos 没意义，
        # 而且 _auto_through 的 0.8 秒缓冲会让窗口在拖动过程中反复切换样式
        try:
            self._hover_until = time.time() + 3.0
            self._set_through_soft(False)
        except Exception:
            pass
        try:
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            # 只记起点，先不进入拖动状态。
            # 一按下就跟手的话，鼠标扫过面板顶部那几像素、或者在游戏里点一下，
            # 窗口就会被拖走（实测被拖到 (-3,-4)，整个跑到屏幕外）。
            # 必须真的移动超过 5px 才算拖，见 _drag_tick。
            self._drag_pending = (pt.x, pt.y, pt.x - r.left, pt.y - r.top)
        except Exception as ex:
            _dlog("start_drag 取位置失败 " + repr(ex))
            self._drag_pending = None
            self._drag = None
            return
        self._drag = None
        self._drag_t0 = time.time()
        _dlog("start_drag pending=" + repr(self._drag_pending))
        self._drag_job = self.after(15, self._drag_tick)

    # ---------- 队伍聊天 OCR ----------
    def _ocr_log(self, msg):
        try:
            p = os.path.join(_BASE, "ocr.log")
            if os.path.exists(p) and os.path.getsize(p) > 400000:
                return
            with open(p, "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + msg + "\n")
        except Exception:
            pass

    def _chat_box_overlaps_self(self, x1, y1, x2, y2):
        """面板是置顶窗口，如果它压在聊天区上，OCR 抓到的就是它自己。
        判断用物理像素：config 里存的是逻辑宽的窗口坐标，要按 DPI 换算。"""
        try:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            u.GetWindowRect.restype = ctypes.c_bool
            r = wintypes.RECT()
            if not u.GetWindowRect(self._hwnd, ctypes.byref(r)):
                return False
            l, t, rr, b = r.left, r.top, r.right, r.bottom
            return not (rr <= x1 or l >= x2 or b <= y1 or t >= y2)
        except Exception:
            return False

    def _chat_ocr_tick(self):
        """截屏幕聊天区 → OCR → 找「XX - 闪现 / XX - R」→ 自动记时。"""
        if not self.conf.get("chat_ocr", True):
            return
        if not self.raw_data and not self.simulate:
            return
        now = time.time()
        if now - self._chat_last < 0.8:
            return
        self._chat_last = now

        if self.chat_ocr is None:
            self.chat_ocr = ChatOCR()
            if not self.chat_ocr.start():
                # 引擎真起不来就别每 0.8 秒重试一次（每次要 3 秒，会把界面拖死）
                self._ocr_log("ENGINE FAIL " + (self.chat_ocr.err or "")[:200])
                self._flash_msg("OCR 起不来：" + (self.chat_ocr.err or "")[:24])
                self.chat_ocr = None
                self.conf["chat_ocr"] = False
                return
            self._ocr_log("ENGINE ok")

        try:
            from PIL import Image, ImageGrab
            u = ctypes.WinDLL("user32")
            sw, sh = screen_px()
            b = self._chat_box
            x1, y1 = int(sw * b[0]), int(sh * b[1])
            x2, y2 = int(sw * (b[0] + b[2])), int(sh * (b[1] + b[3]))
            # 老配置里可能存成 [x1,y1,x2,y2]（x2/y2 当宽高用 → 越界）。
            # 越界一律夹回屏幕内，顺便把区域压到合理大小。
            x1 = max(0, min(x1, sw - 40))
            y1 = max(0, min(y1, sh - 40))
            x2 = max(x1 + 40, min(x2, sw))
            y2 = max(y1 + 40, min(y2, sh))
            img = None
            hid = False
            try:
                # 面板压住聊天区时会把自己的文字拍进去，先缩起来再拍
                if self._chat_box_overlaps_self(x1, y1, x2, y2):
                    self.withdraw()
                    hid = True
                    self.update_idletasks()
                    time.sleep(0.05)
                img = ImageGrab.grab(bbox=(x1, y1, x2, y2))
            finally:
                if hid:
                    self.deiconify()
                    self.attributes("-topmost", True)
            img = img.resize((int(img.width * 1.3), int(img.height * 1.3)),
                             Image.LANCZOS)
            img.save(self._chat_shot)
        except Exception:
            return

        # 聊天区一个像素都没变就别跑 OCR（一次要 3.5 秒）
        try:
            _hh = hash(img.tobytes())
        except Exception:
            _hh = None
        if _hh is not None and _hh == getattr(self, "_chat_hash", None):
            return
        self._chat_hash = _hh

        lines = self.chat_ocr.read(self._chat_shot)
        if self.chat_ocr.err:
            self._ocr_log("ERR " + self.chat_ocr.err)
        if not lines:
            return
        if len(self._chat_seen) < 60:
            for _ln in lines:
                self._ocr_log("RAW " + repr(_ln))

        players = self.raw_data.get("allPlayers") or []
        for ln in lines:
            p = parse_chat_ping(ln)
            if not p:
                continue
            kind, names = p
            pos = self._match_chat_pos(names, players)
            if not pos:
                self._ocr_log("NOMATCH %r names=%r" % (re.sub(r"\s+", "", ln)[:60], names))
                continue
            key = (kind, pos, re.sub(r"\s+", "", ln)[:48])
            if key in self._chat_seen:
                continue
            self._chat_seen.add(key)
            self._ocr_log("PING %s %s <- %r" % (kind, pos, re.sub(r"\s+", "", ln)[:60]))
            if len(self._chat_seen) > 400:
                self._chat_seen.clear()
            if kind == "flash":
                if self.flash_exp.get(pos, 0) <= 0:
                    self._toggle_flash(pos)
                    self._flash_msg(f"读到 {pos} 闪现 · 已记 5:00")
            else:
                if self.ult_exp.get(pos, 0) <= 0:
                    self._toggle_ult(pos)
                    self._flash_msg(f"读到 {pos} 大招 · 已开始计时")

    def _match_chat_pos(self, names, players):
        """把聊天里的名字对到位置。名字可能是英雄名或玩家名。"""
        if not players:
            return None
        best = None
        for p in players:
            pos = (p.get("position") or "").upper()
            if pos not in POS_ORDER:
                continue
            cn = (p.get("championName") or "").strip()
            sn = (p.get("summonerName") or "").strip()
            rn = (p.get("riotIdGameName") or "").strip()
            cands = [x for x in (cn, sn, rn, sn.split("#")[0]) if x]
            for nm in names:
                for c in cands:
                    if c and (nm == c or nm in c or c in nm):
                        best = pos
                        break
                if best:
                    break
            if best:
                break
        if best:
            return best

        # 精确匹配全挂：OCR 常把英雄称号认错一两个字（「弗雷尔卓德之心」→「雪格兰之盾」）。
        # 拿 Data Dragon 的英雄名表做模糊匹配，同时也比对全队玩家手上的英雄。
        pool = []
        for p in players:
            pos = (p.get("position") or "").upper()
            if pos not in POS_ORDER:
                continue
            cn = (p.get("championName") or "").strip()
            if cn:
                pool.append((cn, pos))
        for champ in list(ULT_CD.keys()):
            for p in players:
                pos = (p.get("position") or "").upper()
                if pos in POS_ORDER and champ != (p.get("championName") or ""):
                    continue
        try:
            import difflib
            for nm in names:
                if len(nm) < 2:
                    continue
                for champ, pos in pool:
                    r = difflib.SequenceMatcher(None, nm, champ).ratio()
                    if r >= 0.5:
                        self._ocr_log("FUZZY %r ~ %r (%.2f) -> %s" % (nm, champ, r, pos))
                        return pos
        except Exception:
            pass
        return None

    def _toggle_chat_ocr(self):
        on = not self.conf.get("chat_ocr", True)
        self.conf["chat_ocr"] = on
        save_conf(self.conf)
        if not on and self.chat_ocr:
            self.chat_ocr.stop()
            self.chat_ocr = None
        self._flash_msg("读聊天记录 开" if on else "读聊天记录 关")

    def _ocr_preview(self):
        """马上抓一帧聊天区，把 OCR 原文和解析结果摊开给你看。

        不用等游戏里真有人发 ping —— 用来先确认「框选对不对」「认字准不准」。
        打勾那几行是认成技能 ping 的，后面写着归到哪个位置。
        """
        if self.chat_ocr is None:
            self.chat_ocr = ChatOCR()
            if not self.chat_ocr.start():
                messagebox.showerror(
                    APP_NAME, "OCR 起不来：\n" + (self.chat_ocr.err or "")[:400])
                self.chat_ocr = None
                return
        shot = None
        try:
            from PIL import Image, ImageGrab
            u = ctypes.WinDLL("user32")
            sw, sh = screen_px()
            b = self._chat_box
            x1, y1 = int(sw * b[0]), int(sh * b[1])
            x2, y2 = int(sw * (b[0] + b[2])), int(sh * (b[1] + b[3]))
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = max(x1 + 40, min(x2, sw)), max(y1 + 40, min(y2, sh))
            hid = False
            try:
                if self._chat_box_overlaps_self(x1, y1, x2, y2):
                    self.withdraw()
                    hid = True
                    self.update_idletasks()
                    time.sleep(0.05)
                img = ImageGrab.grab(bbox=(x1, y1, x2, y2))
            finally:
                if hid:
                    self.deiconify()
                    self.attributes("-topmost", True)
            img = img.resize((int(img.width * 1.3), int(img.height * 1.3)),
                             Image.LANCZOS)
            shot = os.path.join(safe_tmp_dir(), "econ_chat_preview.png")
            img.save(shot)
        except Exception as e:
            messagebox.showerror(APP_NAME, "截图失败：\n%r" % (e,))
            return

        lines = self.chat_ocr.read(shot) or []
        players = self.raw_data.get("allPlayers") or []
        rows, hits = [], 0
        for ln in lines:
            p = parse_chat_ping(ln)
            if p:
                kind, names = p
                pos = self._match_chat_pos(names, players)
                hits += 1
                rows.append("● %s\n     → %s  %r  %s"
                            % (ln, "闪现" if kind == "flash" else "大招",
                               names, pos or "（对不上位置）"))
            else:
                rows.append("· " + ln)
        body = ("区域 %d,%d → %d,%d   （右键「框选聊天区」可重设）\n"
                "认出 %d 行文字，其中 %d 行是技能 ping\n"
                "当前对局玩家：%d 人\n%s\n\n%s"
                % (x1, y1, x2, y2, len(lines), hits, len(players),
                   "─" * 46,
                   "\n".join(rows) if rows else "（这一片一个字都没认出来）"))

        top = tk.Toplevel(self)
        top.title("OCR 试读 · %s" % BUILD_ID[-4:])
        top.configure(bg=BG)
        top.attributes("-topmost", True)
        txt = tk.Text(top, bg="#0d0f16", fg=FG, font=("Microsoft YaHei", 9),
                      width=62, height=min(30, max(12, len(rows) + 8)),
                      wrap="word", relief="flat", padx=10, pady=8)
        txt.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        txt.insert("1.0", body)
        txt.config(state="disabled")
        bar = tk.Frame(top, bg=BG)
        bar.pack(fill="x", padx=8, pady=(0, 8))
        tk.Button(bar, text="打开截图", command=lambda: os.startfile(shot),
                  bg="#21262d", fg=FG, relief="flat", padx=10,
                  font=("Microsoft YaHei", 8)).pack(side="left")
        tk.Button(bar, text="关闭", command=top.destroy,
                  bg="#21262d", fg=FG, relief="flat", padx=10,
                  font=("Microsoft YaHei", 8)).pack(side="right")
        self._ocr_log("PREVIEW lines=%d hits=%d box=%s"
                      % (len(lines), hits, self._chat_box))

    def _set_chat_box(self):
        """框选聊天区域：3 秒后让用户把鼠标移到左上角按 F8，再移到右下角按 F8。"""
        self._flash_msg("3 秒后把鼠标移到聊天区左上角，按 F8 …")
        self._box_stage = 0

        def step1():
            self._box_p1 = get_cursor_pos()
            self._flash_msg("好。现在移到右下角，按 F8")
            self._box_stage = 1

        self.after(3000, step1)

    def _box_step2(self):
        if getattr(self, "_box_stage", 0) != 1:
            return
        self._box_stage = 0
        x2, y2 = get_cursor_pos()
        x1, y1 = self._box_p1
        if x2 <= x1 or y2 <= y1:
            self._flash_msg("右下角没在左上角之后，重来")
            return
        u = ctypes.WinDLL("user32")
        sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        self._chat_box = [round(x1 / sw, 4), round(y1 / sh, 4),
                          round((x2 - x1) / sw, 4), round((y2 - y1) / sh, 4)]
        self.conf["chat_box"] = self._chat_box
        save_conf(self.conf)
        self._flash_msg(f"聊天区已存 {x1},{y1} → {x2},{y2}")

    def _drag_tick(self):
        """轮询式拖动：按住并移动超过 5 像素才真正开始跟手，松开自动结束。

        两道保护：
        1. 门槛：单击不算拖。_start_drag 只记 _drag_pending，
           这里比对光标位移，超过 5px 才把 _drag 设上。
           否则鼠标扫过面板顶部或者在游戏里点一下，窗口就被拖走了。
        2. 寿命：_drag 是"粘住"状态，一旦某次松开丢了（鼠标在游戏窗口上
           松开、游戏抢了焦点等），窗口会永久跟着鼠标跑。超过 60 秒无条件收手。
        """
        try:
            h = self._hwnd or self._top_hwnd() or self.winfo_id()
            if not h:
                self._drag_job = None
                _dlog("drag_tick 没有句柄，放弃")
                return
            self._hwnd = h
            if time.time() - getattr(self, "_drag_t0", 0) > 60:
                _dlog("drag_tick 超过 60 秒，收手")
                self._end_drag(None)
                return
            if not (user32.GetAsyncKeyState(0x01) & 0x8000):
                _dlog("drag_tick 左键已松开")
                self._end_drag(None)
                return
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            if self._drag is None:
                p = getattr(self, "_drag_pending", None)
                if not p:
                    self._drag_job = None
                    _dlog("drag_tick 没有 pending，停")
                    return
                dx = abs(pt.x - p[0]) + abs(pt.y - p[1])
                if dx < 5:
                    self._drag_job = self.after(15, self._drag_tick)
                    return
                self._drag = (p[2], p[3])      # 抓取点用按下那一刻的偏移
                self._drag_pending = None
                _dlog("drag_tick 起拖 位移=%d 抓取点=%r" % (dx, self._drag))
            user32.SetWindowPos(self._hwnd, None,
                                pt.x - self._drag[0], pt.y - self._drag[1],
                                0, 0, 0x0001 | 0x0004)   # NOSIZE | NOZORDER
            self._drag_job = self.after(15, self._drag_tick)
        except Exception as ex:
            self._drag_job = None
            _dlog("drag_tick 异常 " + repr(ex))

    def _on_drag(self, e):
        """事件通道保留作冗余；真正干活的是 _drag_tick。"""
        pass

    def _end_drag(self, e):
        self._pos_dirty = True
        """松开后：贴边吸附 + 记住位置（同样用 Win32 物理坐标）。"""
        try:
            if self._drag_job:
                self.after_cancel(self._drag_job)
        except Exception:
            pass
        self._drag_job = None
        had_drag = self._drag is not None
        self._drag = None
        self._drag_pending = None
        if not had_drag:
            return        # 没有真的拖动过（只是窗口被 Tk 挪了），别把那个位置写进 config
        h = self._hwnd or self._top_hwnd() or self.winfo_id()
        if self.locked or not h:
            _dlog("end_drag 跳过 locked=%s h=%s" % (self.locked, h))
            return
        try:
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            # config 存的是逻辑坐标（_restore_geometry 用 geometry("+x+y")），
            # GetWindowRect 给的是物理像素。不除 k 的话存进去 1.5 倍大的数，
            # 下次启动就往右下跑一截，一路越跑越歪。
            dpi = 96
            try:
                dpi = int(user32.GetDpiForWindow(h)) or 96
            except Exception:
                dpi = 96
            k = dpi / 96.0
            x, y = int(round(r.left / k)), int(round(r.top / k))
            # 不做吸边：贴边自动吸附会把窗口吸到 24，而 0/24 这种坐标下次启动会被当成
            # "没存过"，位置就永远记不住。用户拖到哪就是哪。
            # 这里不再否决 (<30,<30)：had_drag 已经证明是用户真的拖过去了，
            # 早先那条 "左上角就丢弃" 会把用户拖到左上角的操作变成"拖不动"。
            if x < 0 and y < 0:
                _dlog("end_drag 拒绝负坐标 %r" % ((x, y),))
                return
            x, y = max(0, x), max(0, y)
            self.conf["x"], self.conf["y"] = x, y
            self._target = (x, y)
            save_conf(self.conf)
            _dlog("end_drag 保存 %r dpi=%s" % ((x, y), dpi))
        except Exception as ex:
            _dlog("end_drag 异常 " + repr(ex))

    def _toggle_sim(self):
        """演示模式：不连游戏，数字是假的。只在录屏/给朋友演示界面时用。"""
        self.simulate = not self.simulate
        self.conf["sim"] = self.simulate
        save_conf(self.conf)
        self.state_lbl.config(text="演示" if self.simulate else "等待对局",
                              fg=ACCENT if self.simulate else WARN)

    def _set_alpha(self, v):
        self.conf["alpha"] = v
        save_conf(self.conf)
        self.attributes("-alpha", min(float(v), 0.96))

    def _toggle_trans(self):
        """半透明背景 / 实色背景。

        用整体 alpha，不用 -transparentcolor：后者能把背景抠成"洞"，
        但被抠掉的像素连鼠标一起穿透，空白处既拖不了也点不了。
        """
        self.transparent = not self.transparent
        self.conf["transparent"] = self.transparent
        save_conf(self.conf)
        a = 0.72 if self.transparent else min(float(self.conf.get("alpha", 0.96)), 0.96)
        self.attributes("-alpha", a)
        self._flash_msg("背景 半透明" if self.transparent else "背景 实色")


    def _toggle_lock(self):
        self.locked = not self.locked
        self.conf["locked"] = self.locked
        save_conf(self.conf)
        self.msg_lbl.config(text="已锁定" if self.locked else "Ctrl 闪 · Ctrl+Shift 大",
                            fg=WARN if self.locked else MUTE)

    def _reset_pos(self):
        self.locked = False
        self.conf["locked"] = False
        self.geometry("+1200+120")
        self._save_pos()

    def _reload_prices(self):
        try:
            if os.path.exists(ITEM_CACHE):
                os.remove(ITEM_CACHE)
        except Exception:
            pass
        self.prices = {}
        self._load_prices_async()

    def _save_pos(self):
        # 只有用户亲手拖动过才存，避免把异常位置固化进 config
        if not getattr(self, "_pos_dirty", False):
            return
        """把当前真实窗口位置写进 config。拿不到就静默跳过，绝不阻断退出。

        注意：这个方法以前根本不存在，_quit() 第一行就调用它 →
        AttributeError → self.destroy() 永远不执行 →
        点右上角 ✕ 一点反应都没有（"退出都退不了"就是这么来的）。
        """
        try:
            h = 0
            try:
                h = self._hwnd or self._top_hwnd() or self.winfo_id()
            except Exception:
                h = 0
            if not h:
                return
            r = wintypes.RECT()
            if not user32.GetWindowRect(h, ctypes.byref(r)):
                return
            k = 1.0
            try:
                dpi = user32.GetDpiForWindow(h)
                if dpi:
                    k = dpi / 96.0
            except Exception:
                k = 1.0
            x, y = int(r.left / k), int(r.top / k)
            if 0 <= x < 6000 and 0 <= y < 6000:
                self.conf["x"], self.conf["y"] = x, y
                save_conf(self.conf)
        except Exception as e:
            _err("save_pos", e)

    def _quit(self):
        # 三步都各自 try：任何一步失败都不许把退出卡住。
        try:
            self._save_pos()
        except Exception:
            pass
        try:
            self.chat_ocr.stop()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        # 热键消息泵 / 键盘钩子 / PowerShell OCR 子进程会拖住解释器，
        # 走到这里直接硬退，保证点了 ✕ 就一定关得掉。
        try:
            os._exit(0)
        except Exception:
            pass

    # ---------- 数据 ----------
    # ---------- 界面 ----------

    def _build(self):
        wrap = tk.Frame(self, bg=BG, highlightbackground=LINE, highlightthickness=1)
        wrap.pack(fill="both", expand=True)

        # 拖动条：7px 高、颜色只跟键色差一丁点，肉眼几乎看不出，专供拖动
        self.drag_strip = tk.Frame(wrap, bg=DRAG_BG, height=7)
        self.drag_strip.pack(fill="x")
        self.drag_strip.pack_propagate(False)

        bar = tk.Frame(wrap, bg=BG)
        bar.pack(fill="x", padx=10, pady=(7, 0))
        tk.Label(bar, text="对位经济", bg=BG, fg=FG,
                 font=("Microsoft YaHei", 9, "bold")).pack(side="left")
        self.state_lbl = tk.Label(bar, text="等待对局", bg=BG, fg=WARN,
                                  font=("Microsoft YaHei", 8))
        self.state_lbl.pack(side="left", padx=5)
        self.close_lbl = close = tk.Label(bar, text="✕", bg=BG, fg=DIM,
                                          font=("Segoe UI", 9), cursor="hand2")
        close.pack(side="right", padx=(6, 0))
        close.bind("<Button-1>", lambda e: self._quit())
        self.time_lbl = tk.Label(bar, text="00:00", bg=BG, fg=DIM,
                                 font=("Consolas", 8))
        self.time_lbl.pack(side="right", padx=(0, 2))

        tot = tk.Frame(wrap, bg=BG)
        tot.pack(fill="x", padx=12, pady=(1, 5))
        self.total_lbl = tk.Label(tot, text="+0", bg=BG, fg=FG,
                                  font=("Microsoft YaHei", 23, "bold"))
        self.total_lbl.pack(side="left")
        self.eq_lbl = tk.Label(tot, text="≈0.0 大件", bg=BG, fg=DIM,
                               font=("Microsoft YaHei", 8))
        self.eq_lbl.pack(side="left", padx=6, pady=(7, 0))
        self.win_lbl = tk.Label(tot, text="", bg=BG, fg=MUTE,
                                font=("Microsoft YaHei", 8), anchor="e")
        self.win_lbl.pack(side="right", pady=(7, 0))
        self.adv_lbl = tk.Label(tot, text="", bg=BG, fg=MUTE,
                                font=("Microsoft YaHei", 9, "bold"))

        tk.Frame(wrap, bg=LINE, height=1).pack(fill="x", padx=8)

        body = tk.Frame(wrap, bg=BG)
        body.pack(fill="x", padx=10, pady=5)
        for i, pos in enumerate(POS_ORDER):
            base = BG2 if i % 2 == 0 else BG
            holder = tk.Frame(body, bg=base)
            holder.pack(fill="x", pady=1)
            r = tk.Frame(holder, bg=base, highlightthickness=1,
                         highlightbackground=base)
            r.pack(fill="x")
            tk.Label(r, text=POS_LABEL[pos], bg=base, fg=DIM, width=2,
                     font=("Microsoft YaHei", 9)).pack(side="left", padx=(5, 2))
            mine = tk.Label(r, text="0", bg=base, fg=FG, width=6, anchor="e",
                            font=("Consolas", 9))
            mine.pack(side="left")
            tk.Label(r, text="←", bg=base, fg=MUTE,
                     font=("Consolas", 8)).pack(side="left")
            enemy = tk.Label(r, text="0", bg=base, fg=FG, width=6, anchor="w",
                             font=("Consolas", 9))
            enemy.pack(side="left")
            fl = tk.Label(r, text="✓", bg=base, fg=MUTE, width=5, anchor="e",
                          font=("Microsoft YaHei", 8), cursor="hand2")
            fl.pack(side="right", padx=(0, 5))
            fl.bind("<Button-1>", lambda e, p=pos: self._toggle_flash(p))
            ul = tk.Label(r, text="R", bg=base, fg=MUTE, width=5, anchor="e",
                          font=("Microsoft YaHei", 8), cursor="hand2")
            ul.pack(side="right", padx=(0, 2))
            ul.bind("<Button-1>", lambda e, p=pos: self._toggle_ult(p))
            diff = tk.Label(r, text="0", bg=base, fg=DIM, width=7, anchor="e",
                            font=("Consolas", 9, "bold"))
            diff.pack(side="right", padx=(0, 2))
            self.rows[pos] = (mine, enemy, diff, r, base)
            self.flash_lbl[pos] = fl
            self.ult_lbl[pos] = ul

        act = tk.Frame(wrap, bg=BG)
        act.pack(fill="x", padx=10, pady=(1, 3))
        self.copy_btn = tk.Label(act, text=" 复制到剪贴板 ", bg=KEY_BG, fg=FG,
                                 font=("Microsoft YaHei", 9), cursor="hand2",
                                 padx=6, pady=3, bd=1, relief="solid",
                                 highlightthickness=0)
        self.copy_btn.pack(side="left")
        self.copy_btn.bind("<Button-1>", lambda e: self._copy_chat())
        self.hint_lbl = tk.Label(act, text="右键更多", bg=BG, fg=MUTE,
                                 font=("Microsoft YaHei", 7))
        self.hint_lbl.pack(side="right", pady=(3, 0))

        foot = tk.Frame(wrap, bg=BG)
        foot.pack(fill="x", padx=10, pady=(0, 6))
        self.msg_lbl = tk.Label(foot, text="Ctrl 闪 · Ctrl+Shift 大 · F7 穿透",
                                bg=BG, fg=MUTE,
                                font=("Microsoft YaHei", 7))
        self.msg_lbl.pack(side="left")
        tk.Label(foot, text="Riot 官方 API", bg=BG, fg=MUTE,
                 font=("Microsoft YaHei", 7)).pack(side="right")

        # 整窗可拖：先递归绑拖动，再把有自己功能的控件覆盖回来。
        # （只绑顶部三条的话，按在数字上就没反应 —— 那才是"拖不动"。）
        def bind_drag_deep(w):
            try:
                w.bind("<Button-1>", self._start_drag)
                w.bind("<B1-Motion>", self._on_drag)
                w.bind("<ButtonRelease-1>", self._end_drag)
            except Exception:
                pass
            for c in w.winfo_children():
                bind_drag_deep(c)

        bind_drag_deep(self)
        for pos in POS_ORDER:
            self.flash_lbl[pos].bind("<Button-1>",
                                     lambda e, p=pos: self._toggle_flash(p))
            self.ult_lbl[pos].bind("<Button-1>",
                                   lambda e, p=pos: self._toggle_ult(p))
        self.copy_btn.bind("<Button-1>", lambda e: self._copy_chat())
        try:
            self.close_lbl.bind("<Button-1>", lambda e: self._quit())
        except Exception:
            pass

        self.menu = tk.Menu(self, tearoff=0, bg=BG, fg=FG,
                            activebackground="#21262d", activeforeground=FG)
        self.menu.add_command(label="v%s · %s  （看这里确认版本）"
                                    % (APP_VER, BUILD_ID[-4:]),
                              command=self._show_diag)
        self.menu.add_separator()
        self.menu.add_command(label="诊断信息", command=self._show_diag)
        self.menu.add_command(label="演示模式（假数据，录屏用）",
                              command=self._toggle_sim)
        self.menu.add_command(label="锁定 / 解锁穿透（F7）",
                              command=self._toggle_through)
        self.menu.add_command(label="自动跟随光标：开 / 关",
                              command=self._toggle_auto_through)
        self.menu.add_command(label="背景 半透明 / 实色", command=self._toggle_trans)
        self.menu.add_command(label="隐藏 / 显示（F6）", command=self._toggle_hide)
        self.menu.add_command(label="语音播报 开 / 关（Ctrl+Alt+M）",
                              command=self._toggle_voice)
        self.menu.add_separator()
        self.menu.add_command(label="读队伍聊天：开 / 关", command=self._toggle_chat_ocr)
        self.menu.add_command(label="框选聊天区（F8）", command=self._set_chat_box)
        self.menu.add_command(label="看一眼 OCR 现在读到什么", command=self._ocr_preview)
        self.menu.add_separator()
        self.menu.add_command(label="清空全部闪现 CD", command=self._clear_flash)
        self.menu.add_command(label="清空全部大招 CD", command=self._clear_ult)
        sub = tk.Menu(self.menu, tearoff=0, bg=BG, fg=FG,
                      activebackground="#21262d", activeforeground=FG)
        for a in (0.72, 0.85, 0.90, 1.0):
            sub.add_command(label="%d%%" % int(a * 100),
                            command=lambda v=a: self._set_alpha(v))
        self.menu.add_cascade(label="透明度", menu=sub)
        sub2 = tk.Menu(self.menu, tearoff=0, bg=BG, fg=FG,
                       activebackground="#21262d", activeforeground=FG)
        # 300 × 100/(100+18) = 254.24 —— 老版本写的 255 是错的
        for sec, tag in ((300, "300 秒（没带星界洞悉）"),
                         (254, "254 秒（星界洞悉 +18）"),
                         (250, "250 秒（星界 + 装备急速）")):
            sub2.add_command(label=tag, command=lambda v=sec: self._set_flash_cd(v))
        self.menu.add_cascade(label="闪现 CD", menu=sub2)
        self.menu.add_command(label="锁定位置", command=self._toggle_lock)
        self.menu.add_command(label="重置位置", command=self._reset_pos)
        self.menu.add_separator()
        self.menu.add_command(label="重新拉装备价格表", command=self._reload_prices)
        self.menu.add_separator()
        self.menu.add_command(label="%s v%s · %s" % (APP_NAME, APP_VER, BUILD_ID),
                              state="disabled")
        self.menu.add_command(label="退出", command=self._quit)
        self.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))

    # ---------- 穿透 / 隐藏 / 位置 ----------

    def _set_through_soft(self, on):
        """只改穿透状态，不写配置 —— 自动跟随每秒都在调，写盘会把它写烂。"""
        on = bool(on)
        if on == self.through:
            return
        self.through = on
        if not self._hwnd:
            self._resolve_hwnd()
        set_click_through(self._hwnd, on)

    def _auto_through_tick(self):
        """光标进面板就变可点，离开就变穿透。"""
        if not self.conf.get("auto_through", True):
            return
        if self._through_locked or self._hidden:
            return
        try:
            pt = get_cursor_pos()
            r = wintypes.RECT()
            h = self._hwnd or self._top_hwnd()
            if not h:
                return
            user32.GetWindowRect(h, ctypes.byref(r))
            pad = 6
            inside = (r.left - pad <= pt[0] <= r.right + pad and
                      r.top - pad <= pt[1] <= r.bottom + pad)
            now = time.time()
            if inside:
                self._hover_until = now + 0.8
            if inside or now < self._hover_until:
                self._set_through_soft(False)
            else:
                self._set_through_soft(True)
        except Exception:
            pass

    def _toggle_auto_through(self):
        cur = bool(self.conf.get("auto_through", True))
        self.conf["auto_through"] = not cur
        save_conf(self.conf)
        self._flash_msg("自动跟随光标 " + ("关" if cur else "开"))
        if cur:
            self._set_through_soft(False)

    def _toggle_through(self):
        """F7：锁定穿透。锁住 = 强制穿透不收光标；解锁 = 回到自动跟随。"""
        self._through_locked = not self._through_locked
        if self._through_locked:
            self._set_through_soft(True)
            self._flash_msg("穿透 已锁定 · 再按 F7 解锁（或右键菜单）")
        else:
            self._set_through_soft(False)
            self._flash_msg("穿透 已解锁 · 跟随光标")

    def _set_through(self, on):
        self._through_locked = bool(on)
        self._set_through_soft(on)

    def _toggle_hide(self):
        """F6 显隐。

        不要用 Tk 的 withdraw()/deiconify()：本窗口是 overrideredirect 的自绘
        无边框窗口，Tk 在 Windows 上对这类窗口的 deiconify 不会把它显示回来
        （overrideredirect 窗口没有 WM 的 normal 状态，Tk 无从恢复）。
        结果就是按一次 F6 藏起来，之后再也回不来——右键菜单也点不到，只能杀进程。

        改走 Win32 ShowWindow：对任何窗口都有效，Tk 侧状态不受影响。
        """
        self._hidden = not self._hidden
        self._resolve_hwnd()
        h = self._hwnd
        if not h:
            # 拿不到句柄就退回 Tk（至少不会比原来更差）
            self._hidden = not self._hidden
            return
        if self._hidden:
            user32.ShowWindow(h, 0)          # SW_HIDE
        else:
            user32.ShowWindow(h, 4)          # SW_SHOWNOACTIVATE，不抢焦点
            self.attributes("-topmost", True)
            self._pin_pos()

    def _restore_geometry(self):
        try:
            x, y = int(self.conf.get("x") or 0), int(self.conf.get("y") or 0)
        except Exception:
            x, y = 0, 0
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(-200, min(x, sw - 100))
        y = max(0, min(y, sh - 120))
        self.geometry("+%d+%d" % (x, y))
        self._target = (x, y)
        # Tk 的 wm 几何和 Win32 实际位置不同步：mainloop 起来后常把窗口
        # 拉回旧的 (0,0)。这里直接用 SetWindowPos 钉一次物理坐标。
        try:
            h = self._top_hwnd() or self.winfo_id()
            self._resolve_hwnd()
            if self._hwnd:
                h = self._hwnd
            k = 1.0
            try:
                k = float(user32.GetDpiForWindow(h)) / 96.0
            except Exception:
                k = 1.0
            ok = user32.SetWindowPos(h, 0, int(x * k), int(y * k), 0, 0,
                                     0x0001 | 0x0004)
            self._boot_geo = (x, y, int(k * 96), bool(ok))
        except Exception as e:
            _err("restore_geometry", e)
            self._boot_geo = (x, y, 0, False)
        self.conf["x"], self.conf["y"] = x, y
        save_conf(self.conf)

    def _pin_pos(self):
        """把窗口钉回 _target（config 里的逻辑坐标）。"""
        try:
            tgt = getattr(self, "_target", None)
            if not tgt or self._hidden:
                return
            if self._drag is not None or getattr(self, "_drag_pending", None):
                return
            self._resolve_hwnd()
            h = self._hwnd or self._top_hwnd()
            if not h:
                return
            k = 1.0
            try:
                k = float(user32.GetDpiForWindow(h)) / 96.0
            except Exception:
                k = 1.0
            x, y = int(tgt[0] * k), int(tgt[1] * k)
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            if abs(r.left - x) > 2 or abs(r.top - y) > 2:
                user32.SetWindowPos(h, 0, x, y, 0, 0, 0x0001 | 0x0004)
        except Exception:
            pass

    # ---------- 价格表 ----------

    def _load_prices_async(self):
        import threading

        def work():
            try:
                p = load_item_prices()
            except Exception as e:
                _err("load_item_prices", e)
                p = {}
            self.prices = p or {}
            try:
                with open(os.path.join(_BASE, "prices_debug.txt"), "w",
                          encoding="utf-8") as f:
                    f.write("prices=%d\n" % len(self.prices))
            except Exception:
                pass

        t = threading.Thread(target=work, daemon=True)
        t.start()

    # ---------- 热键 ----------

    def _emit_hotkey(self, hid, src="reg"):
        """两道保险（RegisterHotKey + 低级键盘钩子）都会报同一次按键，
        350ms 内同一个 hid 只算一次，否则会开了又立刻关。"""
        now = time.time()
        last = self._hk_last.get(hid, 0.0)
        if now - last < 0.35:
            return
        self._hk_last[hid] = now
        try:
            with open(os.path.join(_BASE, "hotkey.log"), "a", encoding="utf-8") as f:
                f.write("%s hit id=%d src=%s\n"
                        % (time.strftime("%H:%M:%S"), hid, src))
        except Exception:
            pass
        try:
            self._hk_q.put(hid)
        except Exception:
            pass

    def _on_hotkey(self, hid):
        """WM_HOTKEY 只告诉我们按了哪个 id；动作丢回主线程做。

        不能在热键线程里调 self.after（不是线程安全，会静默失效），
        所以只往队列里塞，主线程 _tick -> _drain_hotkeys 取出来执行。
        """
        self._emit_hotkey(hid, "reg")

    def _drain_hotkeys(self):
        for _ in range(8):
            try:
                hid = self._hk_q.get_nowait()
            except Exception:
                return
            try:
                self._dispatch_hotkey(hid)
            except Exception as e:
                _err("dispatch id=%d" % hid, e)

    def _dispatch_hotkey(self, hid):
        if hid == HK_F7:
            self._toggle_through()
        elif hid == HK_F6:
            self._toggle_hide()
        elif hid == HK_F8:
            self._set_chat_box()
        elif hid == HK_CA_X:
            self._copy_chat()
        elif hid == HK_CA_M:
            self._toggle_voice()
        elif 0xB010 <= hid < 0xB020:
            self._toggle_flash(POS_ORDER[hid - 0xB010])
        elif 0xB020 <= hid < 0xB030:
            self._toggle_ult(POS_ORDER[hid - 0xB020])

    def _poll_hotkey(self):
        if getattr(self, "_hotkey_started", False):
            return
        self._hotkey_started = True
        try:
            with open(os.path.join(_BASE, "hotkey.log"), "w", encoding="utf-8") as f:
                f.write("%s start\n" % time.strftime("%H:%M:%S"))
        except Exception:
            pass
        self._start_hotkey_thread()

    def _start_hotkey_thread(self):
        """RegisterHotKey 走系统投递：系统直接把 WM_HOTKEY 塞进注册它的线程
        队列，不经过"读键盘状态"，所以跟完整性级别无关，穿透/游戏前台照样收。
        """
        import threading

        plan = [(HK_F7, 0, 0x76), (HK_F6, 0, 0x75), (HK_F8, 0, 0x77),
                (HK_CA_X, MOD_CONTROL | MOD_ALT, 0x42),
                (HK_CA_M, MOD_CONTROL | MOD_ALT, 0x4D)]
        for i, pos in enumerate(POS_ORDER):
            vk = 0x31 + i
            plan.append((0xB010 + i, MOD_CONTROL, vk))
            plan.append((0xB020 + i, MOD_CONTROL | MOD_SHIFT, vk))

        def pump():
            ok = []
            for hid, mods, vk in plan:
                if user32.RegisterHotKey(None, hid, mods, vk):
                    ok.append(hid)
            with open(os.path.join(_BASE, "hotkey.log"), "a", encoding="utf-8") as f:
                f.write("%s registered %d/%d: %r\n"
                        % (time.strftime("%H:%M:%S"), len(ok), len(plan), ok))
            msg = wintypes.MSG()
            while True:
                try:
                    if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                        if msg.message == WM_HOTKEY:
                            self._on_hotkey(int(msg.wParam))
                        else:
                            user32.TranslateMessage(ctypes.byref(msg))
                            user32.DispatchMessageW(ctypes.byref(msg))
                    else:
                        time.sleep(0.015)
                except Exception:
                    time.sleep(0.05)

        t = threading.Thread(target=pump, daemon=True)
        t.start()
        self._hk_count = 0
        try:
            t2 = threading.Thread(target=self._hook_pump, daemon=True)
            t2.start()
        except Exception:
            pass

    def _hook_pump(self):
        """第二道保险：低级键盘钩子。RegisterHotKey 被别的程序抢注时兜底。"""
        try:
            HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                          wintypes.WPARAM, wintypes.LPARAM)

            def proc(nCode, wParam, lParam):
                try:
                    if nCode == 0 and wParam in (0x0100, 0x0104):
                        kb = ctypes.cast(lParam,
                                         ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        if not (kb.flags & LLKHF_INJECTED):
                            self._hook_key(int(kb.vkCode))
                except Exception:
                    pass
                return user32.CallNextHookEx(0, nCode, wParam, lParam)

            self._hook_proc = HOOKPROC(proc)
            h = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc, None, 0)
            with open(os.path.join(_BASE, "hotkey.log"), "a", encoding="utf-8") as f:
                f.write("%s hook=%s\n" % (time.strftime("%H:%M:%S"), h))
            if not h:
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:
            _err("hook_pump", e)

    def _hook_key(self, vk):
        alt = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
        shift = bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
        ctrl = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
        if vk == 0x76:
            self._emit_hotkey(HK_F7, "hook")
        elif vk == 0x75:
            self._emit_hotkey(HK_F6, "hook")
        elif vk == 0x77:
            self._emit_hotkey(HK_F8, "hook")
        elif ctrl and alt and vk == 0x42:
            self._emit_hotkey(HK_CA_X, "hook")
        elif ctrl and alt and vk == 0x4D:
            self._emit_hotkey(HK_CA_M, "hook")
        elif ctrl and not shift and vk in FLASH_KEYS:
            self._emit_hotkey(0xB010 + POS_ORDER.index(FLASH_KEYS[vk]), "hook")
        elif ctrl and shift and vk in FLASH_KEYS:
            self._emit_hotkey(0xB020 + POS_ORDER.index(FLASH_KEYS[vk]), "hook")

    def _toggle_voice(self):
        self.voice_on = not self.voice_on
        self.conf["voice"] = self.voice_on
        save_conf(self.conf)
        self._flash_msg("语音 开" if self.voice_on else "语音 关")

    # ---------- 闪现 ----------

    def _toggle_flash(self, pos):
        now = time.time()
        left = self.flash_exp.get(pos, 0) - now
        if left > 240:
            self.flash_exp[pos] = 0.0
            self._flash_prev[pos] = 0.0
            self._flash_msg("%s 闪现 已取消" % POS_LABEL[pos])
        else:
            self.flash_exp[pos] = now + self.flash_cd
            self._flash_msg("%s 闪现 %s 倒计时" % (POS_LABEL[pos],
                                                 mmss(self.flash_cd)))
        self._render_flash()

    def _clear_flash(self):
        for p in POS_ORDER:
            self.flash_exp[p] = 0.0
            self._flash_prev[p] = 0.0
        self._render_flash()
        self._flash_msg("闪现已清空")

    def flash_left(self):
        now = time.time()
        return {p: max(0.0, self.flash_exp.get(p, 0) - now) for p in POS_ORDER}

    def _render_flash(self):
        left = self.flash_left()
        for pos, lbl in self.flash_lbl.items():
            s = left[pos]
            if s <= 0:
                lbl.config(text="✓", fg=MUTE)
            elif s <= 10:
                lbl.config(text=mmss(s), fg=RED)
            elif s <= 60:
                lbl.config(text=mmss(s), fg=WARN)
            else:
                lbl.config(text=mmss(s), fg=DIM)
            prev = self._flash_prev.get(pos, 0.0)
            if prev > 0 and s <= 0 and self.voice_on:
                try:
                    say("flash_" + pos.lower())
                except Exception:
                    pass
            self._flash_prev[pos] = s

    def _set_flash_cd(self, sec):
        self.flash_cd = float(sec)
        self.conf["flash_cd"] = float(sec)
        save_conf(self.conf)
        self._flash_msg("闪现 CD = %s 秒" % ("%g" % self.flash_cd))

    # ---------- 大招 ----------

    def _toggle_ult(self, pos):
        now = time.time()
        left = self.ult_exp.get(pos, 0) - now
        champ, level, haste = "", 0, 0
        for p in self.enemy_players:
            if (p.get("position") or "").upper() == pos:
                champ = p.get("championName") or ""
                level = int(p.get("level") or 0)
                haste = player_haste(p)
                break
        if left > 20:
            self.ult_exp[pos] = 0.0
            self._ult_prev[pos] = 0.0
            self._flash_msg("%s 大招 已取消" % POS_LABEL[pos])
        else:
            cd = ult_cd_for(champ, level, haste)
            if cd <= 0:
                # 对面还没学大（level < 6）或读不到对面数据。以前用 `or 90`
                # 兜底，会在面板上显示一个根本不存在的 90 秒倒计时。
                if level <= 0:
                    self._flash_msg("%s 读不到对面数据（不在对局里？）" % POS_LABEL[pos])
                else:
                    self._flash_msg("%s 还没学大招（对面 %d 级）" % (POS_LABEL[pos], level))
                self._render_ult()
                return
            self.ult_exp[pos] = now + cd
            extra = (" · 急速%d" % haste) if haste else ""
            self._flash_msg("%s 大招 %s（%s%s）" % (POS_LABEL[pos], mmss(cd),
                                                  champ or "?", extra))
        self._render_ult()

    def _clear_ult(self):
        for p in POS_ORDER:
            self.ult_exp[p] = 0.0
        self._render_ult()
        self._flash_msg("大招计时已清空")

    def ult_left(self):
        now = time.time()
        return {p: max(0.0, self.ult_exp.get(p, 0) - now) for p in POS_ORDER}

    def _render_ult(self):
        left = self.ult_left()
        for pos, lbl in self.ult_lbl.items():
            s = left[pos]
            if s <= 0:
                lbl.config(text="R", fg=MUTE)
            elif s <= 10:
                lbl.config(text="R%d" % int(s), fg=RED)
            elif s <= 30:
                lbl.config(text="R" + mmss(s), fg=WARN)
            else:
                lbl.config(text="R" + mmss(s), fg=DIM)
            self._ult_prev[pos] = s

    def _tick(self):
        try:
            self._drain_hotkeys()
        except Exception:
            pass
        try:
            self._chat_ocr_tick()
        except Exception:
            pass
        try:
            self._refresh()
        except Exception as e:
            _err("refresh", e)
        try:
            self._render_flash()
        except Exception as e:
            _err("render_flash", e)
        try:
            self._render_ult()
        except Exception as e:
            _err("render_ult", e)
        self.after(500, self._tick)

    def _auto_loop(self):
        """穿透跟随必须跑得快。

        原先挂在 _tick 里（500ms 一轮），光标移进面板后最多要等半秒才变成
        "可点"，手上动作快的根本没等到就已经按下去了 —— 表现就是"拖不动"。
        这里单独 70ms 一轮。
        """
        try:
            self._auto_through_tick()
        except Exception:
            pass
        self._auto_job = self.after(70, self._auto_loop)

    def _refresh(self):
        if self.simulate:
            import math
            t = time.time()
            base = {"TOP": (3200, 3050), "JUNGLE": (2800, 3350), "MIDDLE": (4200, 2900),
                    "BOTTOM": (3900, 4100), "UTILITY": (2100, 2400)}
            s = {}
            for i, (k, (a, b)) in enumerate(base.items()):
                s[k] = (a + int(280 * math.sin(t / 11 + i)),
                        b + int(240 * math.sin(t / 13 + i * 2)))
            gt = 1380 + int(t - self._t0)
            self._window = self._push_window(gt)
            self.cur_cs = int(gt / 60 * 6.4)
            self._render(s, f"{gt // 60:02d}:{gt % 60:02d}")
            return

        data = fetch_live()
        if not data:
            self.state_lbl.config(text="等待对局", fg=WARN)
            self.time_lbl.config(text="--:--")
            self.win_lbl.config(text="", fg=MUTE)
            self.adv_lbl.config(text="未连接", fg=DIM, bg=BG)
            self.adv_lbl.pack(side="right", padx=(0, 8))
            self.total_lbl.config(text="—", fg=DIM)
            self.eq_lbl.config(text="进游戏后自动开始", fg=MUTE)
            for pos in POS_ORDER:
                mine, enemy, diff, _r, _b = self.rows[pos]
                mine.config(text="—", fg=DIM)
                enemy.config(text="—", fg=DIM)
                diff.config(text="", fg=MUTE)
            return
        self.state_lbl.config(text="实况", fg=GREEN)
        self.raw_data = data
        # 第一次成功读到对局数据时，把原始 JSON 落一份，方便排查字段差异
        if not self._debug_dumped:
            self._debug_dumped = True
            try:
                with open(os.path.join(_BASE, "debug_api.json"), "w",
                          encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
            except Exception:
                pass

        players = data.get("allPlayers", [])
        if not getattr(self, "_plog", False):
            self._plog = True
            try:
                path = os.path.join(globals().get("_BASE") or HERE, "prices_debug.txt")
                with open(path, "w", encoding="utf-8") as f:
                    f.write("prices=%d players=%d\n" % (len(self.prices), len(players)))
                    for q in players:
                        f.write("%r %r %s -> %s\n" % (
                            q.get("position"), q.get("team"),
                            [i.get("itemID") for i in (q.get("items") or [])],
                            player_total(q, self.prices)))
            except Exception:
                pass
        ap = data.get("activePlayer", {}) or {}
        active = ap.get("summonerName") or ap.get("riotId") or ""
        _dbg_ap = ap
        my_riot = ap.get("riotId") or ""
        my_gold = int(ap.get("currentGold") or 0)
        # currentGold 只有 activePlayer 有；补刀在 allPlayers[].scores 里
        for p in players:
            nm = p.get("summonerName") or ""
            rid = p.get("riotId") or ""
            if (nm and nm == active) or (my_riot and rid == my_riot):
                sc = p.get("scores")
                if not isinstance(sc, dict):
                    sc = {}
                    p["scores"] = sc
                # 不再注入 currentGold：敌人拿不到，单边算会让对比失真
                self.cur_cs = int(sc.get("creepScore", 0) or 0)
                break
        my_team = "ORDER"
        for p in players:
            if p.get("summonerName") == active:
                my_team = p.get("team", "ORDER")
                break

        mine, theirs = {}, {}
        enemy_players = []
        for p in players:
            pos = (p.get("position") or "").upper()
            val = player_total(p, self.prices)
            if p.get("team") == my_team:
                mine[pos] = mine.get(pos, 0) + val
            else:
                theirs[pos] = theirs.get(pos, 0) + val
                enemy_players.append(p)
        self.enemy_players = enemy_players
        # 总额按队伍求和：1v1 / 大乱斗 / 自定义里 position 常是 NONE，
        # 不能只拿「能配对的行」去算总差，否则我方经济会被整个丢掉
        mine_total = sum(mine.values())
        theirs_total = sum(theirs.values())
        # 有人是 NONE 说明这场没有分配位置（1v1、自定义、乱斗）——
        # 这时候按「上野中下辅」分行全是空的，只看总额
        flat = ("NONE" in mine) or ("NONE" in theirs)
        if not getattr(self, "_plog2", False):
            self._plog2 = True
            try:
                path2 = os.path.join(globals().get("_BASE") or HERE, "prices_debug2.txt")
                with open(path2, "w", encoding="utf-8") as f:
                    f.write("active=%r my_team=%r prices=%d\n" % (active, my_team, len(self.prices)))
                    f.write("names=%r\n" % [q.get("summonerName") for q in players])
                    f.write("mine=%r\ntheirs=%r\n" % (mine, theirs))
            except Exception:
                pass

        # 我是 NONE 而队友都有位置：说明系统没给我分配位置，
        # 我方必然空着一行。把 NONE 那笔钱补到空着的那行上，
        # 否则上路/中路就永远显示 0 ← 敌方，看着像我方没经济。
        if "NONE" in mine and "NONE" not in theirs:
            empty = [q for q in POS_ORDER if q not in mine]
            if len(empty) == 1:
                mine[empty[0]] = mine.pop("NONE")

        out = {}
        for pos in POS_ORDER:
            a, b = mine.get(pos), theirs.get(pos)
            # 一侧缺席也要显示（训练模式/自定义里自己常是 NONE）
            if a is not None or b is not None:
                out[pos] = (a or 0, b or 0)

        flat = ("NONE" in mine) or ("NONE" in theirs)

        # 1v1 / 自定义：我方 position 是 NONE，敌方往往占着 MIDDLE。
        # 这种时候把我方整队配到敌方唯一的那条线上，别让「中路」空着。
        if flat and len(theirs) == 1:
            only_pos = next(iter(theirs))
            # 只有真实位置才能往 out 里塞：KIWI/大乱斗整场 10 个人全是 NONE，
            # 塞个 "NONE" 键进去，_render 拿 self.rows["NONE"] 会 KeyError，
            # 异常被 _tick 吞掉 -> 面板就永远停在 00:00 和全 0。
            if only_pos in POS_ORDER:
                out[only_pos] = (mine.get("NONE", mine_total), theirs[only_pos])
        out["__TOTAL__"] = (mine_total, theirs_total)
        out["__FLAT__"] = flat
        gt = float(data.get("gameData", {}).get("gameTime", 0) or 0)
        self._window = self._push_window(gt)
        self._render(out, f"{int(gt) // 60:02d}:{int(gt) % 60:02d}")
        if self.voice_on:
            try:
                self._check_cannon(gt)
            except Exception:
                pass

    @staticmethod
    def _push_window(gt):
        """还能推多久线，然后必须回城才不至于漏太多。

        回城 8 秒 + 从泉水走回线上约 17 秒 = 往返 25 秒。
        下一波兵在 65 + k*30 秒到达；在它到达前 25 秒必须动身。
        返回值 < 0 表示已经来不及了。
        """
        if gt < 65:
            return None
        k = int((gt - 65) // 30) + 1
        nxt = 65 + k * 30
        return nxt - gt - 25

    def _check_cannon(self, gt):
        """炮车波前 15 秒 / 10 秒各报一次。

        第一波 65s，之后每 30s 一波；每 3 波一个炮车
        -> 第 k 个炮车波的时间 = 65 + (3k-1) * 30
        """
        for k in range(1, 90):
            tc = 65 + (3 * k - 1) * 30
            rem = tc - gt
            if 14.4 <= rem <= 15.6 and (k, 15) not in self._said:
                self._said.add((k, 15))
                say("paoche15")
            elif 9.4 <= rem <= 10.6 and (k, 10) not in self._said:
                self._said.add((k, 10))
                say("paoche10")

    def _render(self, d, gtime):
        tot = d.pop("__TOTAL__", None)
        flat = d.pop("__FLAT__", False)
        if flat and not d:
            pass  # 1v1 已经把我方配到敌方那条线上了，行留着
        total = 0
        worst_pos = None
        worst_abs = -1
        for pos, (a, b) in d.items():
            row = self.rows.get(pos)
            if row is None:
                # 整场没有位置（KIWI / 大乱斗 / 部分自定义）：
                # 五行不参与，只留顶部总额，别让一行 KeyError 把整帧吃掉。
                continue
            diff = a - b
            total += diff
            mine, enemy, dl, frame, base = row
            mine.config(text=fmt(a))
            enemy.config(text=fmt(b))
            sign = "+" if diff >= 0 else "−"
            dl.config(text=f"{sign}{fmt(abs(diff))}",
                      fg=GREEN if diff >= 0 else RED)
            # 只标真正崩的线：落后 300 以上才算，差几十块标橙等于误报
            if diff <= -300 and abs(diff) > worst_abs:
                worst_abs = abs(diff)
                worst_pos = pos

        for pos, (mine, enemy, dl, frame, base) in self.rows.items():
            frame.config(highlightbackground="#f0883e" if pos == worst_pos else base)

        if not d:
            # 一场比赛没有任何位置信息：五行不显示数字，免得看成"经济全员为 0"
            for pos, (mine, enemy, dl, frame, base) in self.rows.items():
                mine.config(text="—", fg=DIM)
                enemy.config(text="—", fg=DIM)
                dl.config(text="", fg=MUTE)
        if not d and tot:
            total = tot[0] - tot[1]
        sign = "+" if total >= 0 else "−"
        self.total_lbl.config(text=f"{sign}{fmt(abs(total))}",
                              fg=GREEN if total >= 0 else RED)
        try:
            mm, ss = gtime.split(":")
            gnum = int(mm) * 60 + int(ss)
        except Exception:
            gnum = 0
        csm = (self.cur_cs / (gnum / 60)) if gnum >= 60 and self.cur_cs else 0
        extra = f" · {csm:.1f}/min" if csm else ""
        self.eq_lbl.config(text=f"≈{abs(total) / 3000:.1f} 大件{extra}")
        # 局面分：经济差 + 对位领先人数 + 补刀
        if flat:
            # 无位置模式（1v1/自定义/乱斗）：只看总经济差 + 补刀，不和「五条线」比
            sc = total / 1000.0 * 30
            sc = max(-100.0, min(100.0, sc))
            if csm:
                sc += max(-10.0, min(10.0, (csm - 6.0) * 3))
        else:
            lead = 0
            for pos, (a, b) in d.items():
                if a - b > 800:
                    lead += 1
            sc = total / 1000.0 * 20
            sc = max(-40.0, min(40.0, sc))
            sc += (lead - 2.5) * 8
            sc += max(-10.0, min(10.0, (csm - 6.0) * 3)) if csm else 0
            sc = max(-100.0, min(100.0, sc))
        if sc >= 50:
            tag, tcol = "大优", GREEN
        elif sc >= 20:
            tag, tcol = "小优", GREEN
        elif sc > -20:
            tag, tcol = "均势", MUTE
        elif sc > -50:
            tag, tcol = "小劣", RED
        else:
            tag, tcol = "大劣", RED
        self.adv_lbl.config(text=tag, fg=tcol, bg=BG)
        self.adv_lbl.pack(side="right", padx=(0, 8))
        self.time_lbl.config(text=gtime)

        w = self._window
        if w is None:
            self.win_lbl.config(text="", fg=MUTE)
        elif w < 0:
            self.win_lbl.config(text="来不及", fg=DIM)
        else:
            self.win_lbl.config(text=f"推 {int(w)}s",
                                fg=MUTE if w >= 15 else (WARN if w >= 5 else RED))

        self.cur_data = dict(d)
        self.cur_time = gtime
        self.cur_total = total
        self.cur_out = dict(d)
        self.cur_time = gtime


if __name__ == "__main__":
    try:
        with open(os.path.join(os.environ.get("TEMP") or "C:\\", "econ_boot0.log"), "a",
                  encoding="utf-8") as _f0:
            _f0.write("%s MAIN ver=%s build=%s frozen=%s exe_dir=%s cwd=%s\n"
                      % (time.strftime("%H:%M:%S"), APP_VER, BUILD_ID,
                         getattr(sys, "frozen", False),
                         os.path.dirname(sys.executable), os.getcwd()))
    except Exception:
        pass
    Board().mainloop()
