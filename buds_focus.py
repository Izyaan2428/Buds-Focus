import ctypes
import io
import json
import math
import os
import queue
import socket
import struct
import sys
import threading
import time
import tkinter as tk
import traceback
import wave
import winsound
from ctypes import wintypes

APP_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(APP_DIR, "session_log.jsonl")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
MAX_LOG_BYTES = 5 * 1024 * 1024

# ---------------------------------------------------------------------------
# Gentle In-Memory Chime (Zero Dependencies)
# ---------------------------------------------------------------------------

def _build_chime_wav() -> bytes:
    rate = 22050
    tones = [(523.25, 0.16), (659.25, 0.24)]  # Soft C5 -> E5
    samples = bytearray()
    for freq, dur in tones:
        n = int(rate * dur)
        for i in range(n):
            t = i / rate
            env = min(1.0, i / (rate * 0.02)) * math.exp(-t * 6.5)
            val = int(math.sin(2.0 * math.pi * freq * t) * env * 7500)
            samples.extend(struct.pack("<h", val))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(samples))
    return buf.getvalue()


CHIME_WAV = _build_chime_wav()


def play_soft_chime():
    try:
        winsound.PlaySound(CHIME_WAV, winsound.SND_MEMORY | winsound.SND_ASYNC)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Local Session Logger & Config
# ---------------------------------------------------------------------------

class SessionLogger:
    """Comprehensive local JSONL logger for debugging angles, drift, throws, and errors."""

    def __init__(self, path: str = LOG_PATH):
        self.path = path
        self.enabled = True
        self._lock = threading.Lock()
        self._rotate_if_needed()

    def _rotate_if_needed(self):
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path) > MAX_LOG_BYTES:
                backup = self.path + ".prev"
                if os.path.exists(backup):
                    os.remove(backup)
                os.replace(self.path, backup)
        except OSError:
            pass

    def log(self, event: str, **fields):
        if not self.enabled and event != "error":
            return
        entry = {"ts": round(time.time(), 3), "event": event, **fields}
        line = json.dumps(entry, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg: dict):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Samsung Galaxy Buds SPP Protocol (RFCOMM)
# ---------------------------------------------------------------------------

GEARMANAGER_UUID = "{2E73A4AD-332D-41FC-90E2-16BEF06523F2}"

CRC16_TAB = [
    0, 4129, 8258, 12387, 16516, 20645, 24774, 28903, 33032, 37161, 41290,
    45419, 49548, 53677, 57806, 61935, 4657, 528, 12915, 8786, 21173, 17044, 29431, 25302,
    37689, 33560, 45947, 41818, 54205, 50076, 62463, 58334, 9314, 13379, 1056, 5121, 25830,
    29895, 17572, 21637, 42346, 46411, 34088, 38153, 58862, 62927, 50604, 54669, 13907,
    9842, 5649, 1584, 30423, 26358, 22165, 18100, 46939, 42874, 38681, 34616, 63455, 59390,
    55197, 51132, 18628, 22757, 26758, 30887, 2112, 6241, 10242, 14371, 51660, 55789,
    59790, 63919, 35144, 39273, 43274, 47403, 23285, 19156, 31415, 27286, 6769, 2640,
    14899, 10770, 56317, 52188, 64447, 60318, 39801, 35672, 47931, 43802, 27814, 31879,
    19684, 23749, 11298, 15363, 3168, 7233, 60846, 64911, 52716, 56781, 44330, 48395,
    36200, 40265, 32407, 28342, 24277, 20212, 15891, 11826, 7761, 3696, 65439, 61374,
    57309, 53244, 48923, 44858, 40793, 36728, 37256, 33193, 45514, 41451, 53516, 49453,
    61774, 57711, 4224, 161, 12482, 8419, 20484, 16421, 28742, 24679, 33721, 37784, 41979,
    46042, 49981, 54044, 58239, 62302, 689, 4752, 8947, 13010, 16949, 21012, 25207, 29270,
    46570, 42443, 38312, 34185, 62830, 58703, 54572, 50445, 13538, 9411, 5280, 1153, 29798,
    25671, 21540, 17413, 42971, 47098, 34713, 38840, 59231, 63358, 50973, 55100, 9939,
    14066, 1681, 5808, 26199, 30326, 17941, 22068, 55628, 51565, 63758, 59695, 39368,
    35305, 47498, 43435, 22596, 18533, 30726, 26663, 6336, 2273, 14466, 10403, 52093,
    56156, 60223, 64286, 35833, 39896, 43963, 48026, 19061, 23124, 27191, 31254, 2801,
    6864, 10931, 14994, 64814, 60687, 56684, 52557, 48554, 44427, 40424, 36297, 31782,
    27655, 23652, 19525, 15522, 11395, 7392, 3265, 61215, 65342, 53085, 57212, 44955,
    49082, 36825, 40952, 28183, 32310, 20053, 24180, 11923, 16050, 3793, 7920,
]


def crc16_ccitt(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = (CRC16_TAB[((crc >> 8) ^ b) & 0xFF] ^ (crc << 8)) & 0xFFFF
    return crc


def build_packet(msg_id: int, payload: bytes = b"") -> bytes:
    size = 1 + len(payload) + 2
    header = bytes([0xFD, size & 0xFF, (size >> 8) & 0x03, msg_id])
    crc = crc16_ccitt(bytes([msg_id]) + payload)
    return header + payload + bytes([crc & 0xFF, (crc >> 8) & 0xFF, 0xDD])


# ---------------------------------------------------------------------------
# Quaternion Math
# ---------------------------------------------------------------------------

def q_norm(q):
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-9:
        return (0.0, 0.0, 0.0, 1.0)
    return (x / n, y / n, z / n, w / n)


def q_dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]


def q_conj(q):
    return (-q[0], -q[1], -q[2], q[3])


def q_mul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return q_norm((
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ))


def q_angle_deg(a, b):
    d = min(1.0, abs(q_dot(a, b)))
    return math.degrees(2.0 * math.acos(d))


def q_gravity_tilt_deg(q, q_ref) -> float:
    q_rel = q_mul(q, q_conj(q_ref))
    x, y, z, w = q_rel
    return math.degrees(2.0 * math.atan2(math.hypot(x, y), math.hypot(z, w)))


def q_nlerp(a, b, alpha):
    if q_dot(a, b) < 0.0:
        b = (-b[0], -b[1], -b[2], -b[3])
    return q_norm((
        a[0] + (b[0] - a[0]) * alpha,
        a[1] + (b[1] - a[1]) * alpha,
        a[2] + (b[2] - a[2]) * alpha,
        a[3] + (b[3] - a[3]) * alpha,
    ))


def q_average(quats):
    if not quats:
        return (0.0, 0.0, 0.0, 1.0)
    ref = quats[0]
    sx = sy = sz = sw = 0.0
    for q in quats:
        if q_dot(ref, q) < 0.0:
            q = (-q[0], -q[1], -q[2], -q[3])
        sx += q[0]
        sy += q[1]
        sz += q[2]
        sw += q[3]
    return q_norm((sx, sy, sz, sw))


# ---------------------------------------------------------------------------
# Bluetooth Discovery (Native Windows BluetoothAPIs.dll — zero subprocesses)
# ---------------------------------------------------------------------------

def discover_buds_mac() -> tuple[str, str] | None:
    try:
        bth = ctypes.WinDLL("BluetoothAPIs.dll")
    except OSError:
        return None

    class SYSTEMTIME(ctypes.Structure):
        _fields_ = [
            ("wYear", wintypes.WORD), ("wMonth", wintypes.WORD), ("wDayOfWeek", wintypes.WORD),
            ("wDay", wintypes.WORD), ("wHour", wintypes.WORD), ("wMinute", wintypes.WORD),
            ("wSecond", wintypes.WORD), ("wMilliseconds", wintypes.WORD),
        ]

    class BLUETOOTH_DEVICE_SEARCH_PARAMS(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("fReturnAuthenticated", wintypes.BOOL),
            ("fReturnRemembered", wintypes.BOOL), ("fReturnUnknown", wintypes.BOOL),
            ("fReturnConnected", wintypes.BOOL), ("fIssueInquiry", wintypes.BOOL),
            ("cTimeoutMultiplier", ctypes.c_ubyte), ("hRadio", wintypes.HANDLE),
        ]

    class BLUETOOTH_DEVICE_INFO(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("Address", ctypes.c_uint64),
            ("ulClassofDevice", wintypes.ULONG), ("fConnected", wintypes.BOOL),
            ("fRemembered", wintypes.BOOL), ("fAuthenticated", wintypes.BOOL),
            ("stLastSeen", SYSTEMTIME), ("stLastUsed", SYSTEMTIME),
            ("szName", wintypes.WCHAR * 248),
        ]

    bth.BluetoothFindFirstDevice.restype = wintypes.HANDLE
    bth.BluetoothFindNextDevice.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    bth.BluetoothFindDeviceClose.argtypes = [wintypes.HANDLE]

    sp = BLUETOOTH_DEVICE_SEARCH_PARAMS()
    sp.dwSize = ctypes.sizeof(sp)
    sp.fReturnAuthenticated = True
    sp.fReturnRemembered = True
    sp.fReturnConnected = True

    di = BLUETOOTH_DEVICE_INFO()
    di.dwSize = ctypes.sizeof(di)

    h = bth.BluetoothFindFirstDevice(ctypes.byref(sp), ctypes.byref(di))
    if not h:
        return None

    best = None
    try:
        while True:
            name = di.szName or ""
            if "buds" in name.lower():
                mac = ":".join(f"{(di.Address >> (8 * i)) & 0xFF:02X}" for i in range(5, -1, -1))
                best = (name, mac)
                if di.fConnected:
                    break
            if not bth.BluetoothFindNextDevice(h, ctypes.byref(di)):
                break
    finally:
        bth.BluetoothFindDeviceClose(h)
    return best


def find_rfcomm_channel(mac: str, uuid_str: str) -> int | None:
    ws2 = ctypes.WinDLL("Ws2_32.dll")
    ole32 = ctypes.WinDLL("ole32.dll")

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class SOCKET_ADDRESS(ctypes.Structure):
        _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]

    class CSADDR_INFO(ctypes.Structure):
        _fields_ = [
            ("LocalAddr", SOCKET_ADDRESS),
            ("RemoteAddr", SOCKET_ADDRESS),
            ("iSocketType", ctypes.c_int),
            ("iProtocol", ctypes.c_int),
        ]

    class SOCKADDR_BTH(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("addressFamily", ctypes.c_ushort),
            ("btAddr", ctypes.c_uint64),
            ("serviceClassId", GUID),
            ("port", ctypes.c_ulong),
        ]

    class WSAQUERYSETW(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("lpszServiceInstanceName", wintypes.LPWSTR),
            ("lpServiceClassId", ctypes.POINTER(GUID)),
            ("lpVersion", ctypes.c_void_p),
            ("lpszComment", wintypes.LPWSTR),
            ("dwNameSpace", wintypes.DWORD),
            ("lpNSProviderId", ctypes.c_void_p),
            ("lpszContext", wintypes.LPWSTR),
            ("dwNumberOfProtocols", wintypes.DWORD),
            ("lpafpProtocols", ctypes.c_void_p),
            ("lpszQueryString", wintypes.LPWSTR),
            ("dwNumberOfCsAddrs", wintypes.DWORD),
            ("lpcsaBuffer", ctypes.POINTER(CSADDR_INFO)),
            ("dwOutputFlags", wintypes.DWORD),
            ("lpBlob", ctypes.c_void_p),
        ]

    wsa_data = ctypes.create_string_buffer(408)
    ws2.WSAStartup(0x0202, wsa_data)

    guid = GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p(uuid_str), ctypes.byref(guid))

    qs = WSAQUERYSETW()
    qs.dwSize = ctypes.sizeof(WSAQUERYSETW)
    qs.dwNameSpace = 16
    qs.lpServiceClassId = ctypes.pointer(guid)
    qs.lpszContext = f"({mac})"

    LUP_FLUSHCACHE = 0x1000
    LUP_RETURN_ADDR = 0x0100
    LUP_RETURN_NAME = 0x0010

    handle = wintypes.HANDLE()
    res = ws2.WSALookupServiceBeginW(
        ctypes.byref(qs), LUP_RETURN_ADDR | LUP_RETURN_NAME, ctypes.byref(handle)
    )
    if res != 0:
        res = ws2.WSALookupServiceBeginW(
            ctypes.byref(qs),
            LUP_FLUSHCACHE | LUP_RETURN_ADDR | LUP_RETURN_NAME,
            ctypes.byref(handle),
        )
        if res != 0:
            return None

    try:
        buf_size = wintypes.DWORD(8192)
        buf = ctypes.create_string_buffer(buf_size.value)
        while True:
            r = ws2.WSALookupServiceNextW(
                handle, LUP_RETURN_ADDR | LUP_RETURN_NAME, ctypes.byref(buf_size), buf
            )
            if r != 0:
                break
            out = ctypes.cast(buf, ctypes.POINTER(WSAQUERYSETW)).contents
            if out.dwNumberOfCsAddrs > 0 and out.lpcsaBuffer:
                remote = out.lpcsaBuffer[0].RemoteAddr
                if remote.lpSockaddr:
                    sa = ctypes.cast(remote.lpSockaddr, ctypes.POINTER(SOCKADDR_BTH)).contents
                    return int(sa.port)
    finally:
        ws2.WSALookupServiceEnd(handle)
    return None


# ---------------------------------------------------------------------------
# Buds IMU Streamer
# ---------------------------------------------------------------------------

class BudsIMUClient:
    def __init__(self, on_quat, on_status, on_busy=None, on_wear=None):
        self.on_quat = on_quat
        self.on_status = on_status
        self.on_busy = on_busy
        self.on_wear = on_wear
        self._stop = threading.Event()
        self._sock = None
        self._thread = None
        self.device_name = ""
        self.mac = ""
        self.connected = False
        self.pkt_count = 0

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        sock = self._sock
        self._sock = None
        self.connected = False
        if sock:
            def _close_bg(s):
                try:
                    s.settimeout(0.25)
                    s.send(build_packet(195, bytes([1])))
                    s.send(build_packet(124, bytes([0])))
                except OSError:
                    pass
                try:
                    s.close()
                except OSError:
                    pass
            threading.Thread(target=_close_bg, args=(sock,), daemon=True).start()

    def _run(self):
        self.on_status("Searching for paired Galaxy Buds...")
        found = discover_buds_mac()
        if not found:
            self.on_status("No paired Galaxy Buds found. Ctrl+Alt+Space still works.")
            return
        self.device_name, self.mac = found
        self.on_status(f"Connecting to {self.device_name}...")

        port = find_rfcomm_channel(self.mac, GEARMANAGER_UUID)
        if port is None:
            self.on_status("Buds not connected—Ctrl+Alt+Space still works.")
            return

        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        sock.settimeout(2.0)
        try:
            sock.connect((self.mac, port))
        except OSError as e:
            if getattr(e, "winerror", None) == 10048:
                self.on_status("Close the Samsung Galaxy Buds app, then click Reconnect.")
                if self.on_busy:
                    self.on_busy(True)
            else:
                self.on_status("Buds unavailable—Ctrl+Alt+Space still works.")
            return

        if self.on_busy:
            self.on_busy(False)
        self._sock = sock
        self.connected = True
        self.on_status(f"Connected to {self.device_name}")

        try:
            sock.send(build_packet(195, bytes([1])))
            sock.send(build_packet(124, bytes([0])))
            time.sleep(0.15)
            sock.send(build_packet(124, bytes([1])))
            time.sleep(0.15)
            sock.send(build_packet(195, bytes([0])))
        except OSError:
            self.connected = False
            self.on_status("Failed to start sensor stream.")
            return

        last_ka = time.time()
        last_retry = time.time()
        self.pkt_count = 0
        buf = bytearray()
        while not self._stop.is_set():
            now = time.time()
            if now - last_ka >= 2.0:
                try:
                    sock.send(build_packet(195, bytes([4])))
                except OSError:
                    break
                last_ka = now
            if self.pkt_count == 0 and now - last_retry >= 3.0:
                try:
                    sock.send(build_packet(124, bytes([1])))
                    sock.send(build_packet(195, bytes([0])))
                except OSError:
                    break
                last_retry = now
            try:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                buf.extend(chunk)
                self._parse(buf)
            except socket.timeout:
                continue
            except OSError:
                break

        self.connected = False
        if not self._stop.is_set():
            self.on_status("Disconnected from Buds. Ctrl+Alt+Space still works.")

    def _parse(self, buf: bytearray):
        while len(buf) >= 6:
            idx = buf.find(b"\xFD")
            if idx == -1:
                buf.clear()
                return
            if idx > 0:
                del buf[:idx]
            if len(buf) < 4:
                return
            size = buf[1] | ((buf[2] & 0x03) << 8)
            total = 1 + 2 + size + 1
            if len(buf) < total:
                return
            pkt = bytes(buf[:total])
            del buf[:total]
            if pkt[-1] != 0xDD:
                continue
            if pkt[3] == 194 and len(pkt) >= 8:
                payload = pkt[4:-3]
                if len(payload) >= 9 and payload[0] == 32:
                    self.pkt_count += 1
                    if self.pkt_count == 1:
                        self.on_status(f"Streaming live from {self.device_name}")
                    qx, qy, qz, qw = struct.unpack("<hhhh", payload[1:9])
                    self.on_quat(q_norm((qx / 10000.0, qy / 10000.0, qz / 10000.0, qw / 10000.0)))
                elif len(payload) >= 1 and payload[0] == 34:
                    if self.on_wear:
                        self.on_wear(False)
                elif len(payload) >= 1 and payload[0] == 33:
                    if self.on_wear:
                        self.on_wear(True)


# ---------------------------------------------------------------------------
# Windows Focus, Window Throw, Monitor Manager & Native System Tray
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

try:
    user32.SetProcessDPIAware()
except Exception:
    pass

MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


IGNORED_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow", "Windows.UI.Core.CoreWindow"}
IGNORED_TITLES = {"Buds Focus", "Windows Input Experience", "Program Manager", "Settings", "PowerToys Quick Access (Preview)", "Command Palette"}


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def get_last_input_tick() -> int:
    """Return Windows tick count (ms) of the last user input without inspecting any keys."""
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if user32.GetLastInputInfo(ctypes.byref(lii)):
        return int(lii.dwTime)
    return 0


def get_idle_seconds() -> float:
    tick = get_last_input_tick()
    if tick == 0:
        return 999.0
    now_ms = kernel32.GetTickCount()
    diff_ms = (now_ms - tick) & 0xFFFFFFFF
    return diff_ms / 1000.0


def is_lshift_down() -> bool:
    return bool(user32.GetAsyncKeyState(0xA0) & 0x8000)


def get_monitors() -> list[dict]:
    monitors = []

    def cb(hmon, hdc, lprect, lparam):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            w = info.rcWork
            monitors.append({
                "left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom,
                "work": (w.left, w.top, w.right, w.bottom),
                "primary": bool(info.dwFlags & 1),
            })
        return True

    user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(cb), 0)
    return monitors


def get_window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def get_window_center(hwnd: int) -> tuple[int, int] | None:
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)


def is_real_app_window(hwnd: int) -> bool:
    if not hwnd or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return False
    cloaked = wintypes.DWORD(0)
    if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
        if cloaked.value != 0:
            return False
    ex_style = user32.GetWindowLongW(hwnd, -20)
    if ex_style & 0x00000080 or ex_style & 0x08000000:
        return False
    if get_window_class(hwnd) in IGNORED_CLASSES:
        return False
    title = get_window_title(hwnd)
    if not title or title in IGNORED_TITLES:
        return False
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    if (rect.right - rect.left) < 120 or (rect.bottom - rect.top) < 80:
        return False
    return True


def focus_window(hwnd: int, move_cursor: bool = False, zone_rect: tuple[int, int, int, int] | None = None) -> bool:
    """Switch focus using standard Windows APIs (no cross-process thread attaching)."""
    if not hwnd or not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
        return False

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)

    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True

    user32.SwitchToThisWindow(hwnd, True)
    if user32.GetForegroundWindow() != hwnd:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)

    if move_cursor:
        center = get_window_center(hwnd)
        if center:
            user32.SetCursorPos(center[0], center[1])
        elif zone_rect:
            l, t, r, b = zone_rect
            user32.SetCursorPos((l + r) // 2, (t + b) // 2)

    return user32.GetForegroundWindow() == hwnd


def move_window_to_rect(hwnd: int, target_work: tuple[int, int, int, int], fill_zone: bool = False) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    was_max = bool(user32.IsZoomed(hwnd))
    if was_max or user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)

    tl, tt, tr, tb = target_work
    tw, th = tr - tl, tb - tt

    if fill_zone:
        nx, ny, nw, nh = tl, tt, tw, th
    else:
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        ww = min(max(320, rect.right - rect.left), tw)
        wh = min(max(240, rect.bottom - rect.top), th)
        nx = tl + (tw - ww) // 2
        ny = tt + (th - wh) // 2
        nw, nh = ww, wh

    user32.SetWindowPos(hwnd, 0, int(nx), int(ny), int(nw), int(nh), 0x0044)
    if was_max and not fill_zone:
        user32.ShowWindow(hwnd, 3)
    return True


# ---------------------------------------------------------------------------
# Native Windows System Tray Icon
# ---------------------------------------------------------------------------

WM_DESTROY = 0x0002
WM_HOTKEY = 0x0312
WM_USER = 0x0400
WM_TRAY = WM_USER + 20
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HICON), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


def create_dot_icon(r: int, g: int, b: int) -> int:
    size = 16
    pixels = bytearray(size * size * 4)
    cx = cy = 7.5
    for y in range(size):
        for x in range(size):
            dist = math.hypot(x - cx, y - cy)
            idx = ((size - 1 - y) * size + x) * 4
            if dist <= 6.2:
                pixels[idx + 0] = b
                pixels[idx + 1] = g
                pixels[idx + 2] = r
                pixels[idx + 3] = 255
            elif dist <= 7.2:
                pixels[idx + 0] = 25
                pixels[idx + 1] = 30
                pixels[idx + 2] = 40
                pixels[idx + 3] = 255

    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = size
    bmi.biHeight = size
    bmi.biPlanes = 1
    bmi.biBitCount = 32

    hdc = user32.GetDC(0)
    ppv = ctypes.c_void_p()
    hbm_color = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(ppv), None, 0)
    if hbm_color and ppv.value:
        ctypes.memmove(ppv.value, bytes(pixels), len(pixels))
    user32.ReleaseDC(0, hdc)

    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    ii = ICONINFO()
    ii.fIcon = True
    ii.hbmMask = hbm_mask
    ii.hbmColor = hbm_color
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))
    if hbm_color:
        gdi32.DeleteObject(hbm_color)
    if hbm_mask:
        gdi32.DeleteObject(hbm_mask)
    return hicon


class SystemTray:
    def __init__(self, on_show, on_recenter, on_pause, on_quit, on_hotkey=None):
        self.on_show = on_show
        self.on_recenter = on_recenter
        self.on_pause = on_pause
        self.on_quit = on_quit
        self.on_hotkey = on_hotkey
        self._hwnd = 0
        self._icons = {}
        self._current_state = None
        self._registered_hotkeys = []
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def _run(self):
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"BudsFocusTray_{os.getpid()}"
        self._wndproc = WNDPROC(self._proc)

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        self._hwnd = user32.CreateWindowExW(0, cls_name, "BudsFocusTray", 0, 0, 0, 0, 0, 0, 0, hinst, 0)
        # Register official Windows global hotkeys (zero keystroke polling)
        mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
        for hk_id, vk in [(1, 0x31), (2, 0x32), (3, 0x52), (4, 0x50), (5, 0x53)]:
            if user32.RegisterHotKey(self._hwnd, hk_id, mods, vk):
                self._registered_hotkeys.append(hk_id)

        self._icons = {
            "main": create_dot_icon(56, 189, 248),
            "left": create_dot_icon(167, 139, 250),
            "paused": create_dot_icon(251, 191, 36),
            "idle": create_dot_icon(139, 149, 168),
        }

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icons["idle"]
        nid.szTip = "Buds Focus — Starting"
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_HOTKEY and self.on_hotkey:
            self.on_hotkey(int(wparam))
            return 0
        if msg == WM_TRAY:
            if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self.on_show()
            elif lparam == WM_RBUTTONUP:
                self._show_menu()
            return 0
        if msg == WM_DESTROY:
            for hk_id in self._registered_hotkeys:
                user32.UnregisterHotKey(hwnd, hk_id)
            self._registered_hotkeys.clear()
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self):
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, 1, "Show Buds Focus")
        user32.AppendMenuW(menu, MF_STRING, 2, "Recenter Main  (Ctrl+Alt+R)")
        user32.AppendMenuW(menu, MF_STRING, 3, "Pause / Resume  (Ctrl+Alt+P)")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, 4, "Quit")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self._hwnd)
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, pt.x, pt.y, 0, self._hwnd, None)
        user32.DestroyMenu(menu)

        if cmd == 1:
            self.on_show()
        elif cmd == 2:
            self.on_recenter()
        elif cmd == 3:
            self.on_pause()
        elif cmd == 4:
            self.on_quit()

    def set_state(self, state: str, tip: str):
        if not self._hwnd or (state == self._current_state and tip == getattr(self, "_last_tip", "")):
            return
        self._current_state = state
        self._last_tip = tip
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_ICON | NIF_TIP
        nid.hIcon = self._icons.get(state, self._icons.get("idle", 0))
        nid.szTip = tip[:127]
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def stop(self):
        if self._hwnd:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            user32.PostMessageW(self._hwnd, WM_DESTROY, 0, 0)
            self._hwnd = 0
        for hicon in self._icons.values():
            if hicon:
                user32.DestroyIcon(hicon)
        self._icons.clear()


# ---------------------------------------------------------------------------
# Zone Tracker
# ---------------------------------------------------------------------------

class ZoneTracker:
    def __init__(self, own_hwnd_getter, on_armed_change=None):
        self.own_hwnd_getter = own_hwnd_getter
        self.on_armed_change = on_armed_change
        self.monitors = get_monitors()
        self.single_screen_mode = len(self.monitors) < 2
        self.zones, self.work_zones = self._build_zones()
        self.last_hwnd = {"main": 0, "left": 0}
        self.last_title = {"main": "No window yet", "left": "No window yet"}
        self.current_fg_zone = None
        self.current_fg_hwnd = 0
        self.scan_visible_windows()

    def _build_zones(self):
        if not self.monitors:
            z = {"left": (0, 0, 960, 1080), "main": (960, 0, 1920, 1080)}
            return z, z
        if len(self.monitors) == 1:
            m = self.monitors[0]
            wl, wt, wr, wb = m["work"]
            mid = (m["left"] + m["right"]) // 2
            wmid = (wl + wr) // 2
            return (
                {"left": (m["left"], m["top"], mid, m["bottom"]), "main": (mid, m["top"], m["right"], m["bottom"])},
                {"left": (wl, wt, wmid, wb), "main": (wmid, wt, wr, wb)},
            )
        sorted_m = sorted(self.monitors, key=lambda x: x["left"])
        left_m = sorted_m[0]
        main_m = next((m for m in sorted_m if m["primary"] and m is not left_m), sorted_m[-1])
        return (
            {
                "left": (left_m["left"], left_m["top"], left_m["right"], left_m["bottom"]),
                "main": (main_m["left"], main_m["top"], main_m["right"], main_m["bottom"]),
            },
            {"left": left_m["work"], "main": main_m["work"]},
        )

    def zone_for_point(self, x: int, y: int) -> str:
        ll, lt, lr, lb = self.zones["left"]
        if ll <= x < lr and lt <= y < lb:
            return "left"
        return "main"

    def _set_armed(self, zone: str, hwnd: int, title: str):
        short = title[:26] + ("…" if len(title) > 26 else "") if title else "No window yet"
        if self.last_hwnd.get(zone) != hwnd:
            self.last_hwnd[zone] = hwnd
            self.last_title[zone] = short
            if self.on_armed_change:
                self.on_armed_change(zone, short)

    def scan_visible_windows(self):
        own = self.own_hwnd_getter()
        found = {}
        ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, lparam):
            if len(found) == 2:
                return False
            if own and (hwnd == own or user32.GetAncestor(hwnd, 2) == own):
                return True
            if not is_real_app_window(hwnd):
                return True
            title = get_window_title(hwnd)
            center = get_window_center(hwnd)
            if not center:
                return True
            zone = self.zone_for_point(center[0], center[1])
            if zone not in found:
                found[zone] = (hwnd, title)
            return True

        user32.EnumWindows(ENUMPROC(cb), 0)
        for z, (hwnd, title) in found.items():
            if not self.last_hwnd[z] or not user32.IsWindow(self.last_hwnd[z]):
                self._set_armed(z, hwnd, title)

    def poll_foreground(self):
        fg = user32.GetForegroundWindow()
        if not fg:
            self.current_fg_zone = None
            self.current_fg_hwnd = 0
            return
        own = self.own_hwnd_getter()
        if own and (fg == own or user32.GetAncestor(fg, 2) == own):
            self.current_fg_zone = None
            self.current_fg_hwnd = 0
            return
        if not is_real_app_window(fg):
            self.current_fg_zone = None
            self.current_fg_hwnd = 0
            return
        title = get_window_title(fg)
        center = get_window_center(fg)
        if not center:
            self.current_fg_zone = None
            self.current_fg_hwnd = 0
            return
        zone = self.zone_for_point(center[0], center[1])
        self.current_fg_zone = zone
        self.current_fg_hwnd = fg
        self._set_armed(zone, fg, title)

    def activate(self, zone: str, move_cursor: bool = False) -> bool:
        hwnd = self.last_hwnd.get(zone, 0)
        if not hwnd or not user32.IsWindow(hwnd):
            self.scan_visible_windows()
            hwnd = self.last_hwnd.get(zone, 0)
        if not hwnd:
            return False
        return focus_window(hwnd, move_cursor=move_cursor, zone_rect=self.zones.get(zone))

    def throw_active_to(self, target_zone: str) -> tuple[bool, str]:
        src_zone = "left" if target_zone == "main" else "main"
        hwnd = self.current_fg_hwnd or self.last_hwnd.get(src_zone, 0)
        if not hwnd or not user32.IsWindow(hwnd):
            return False, ""
        title = get_window_title(hwnd)
        ok = move_window_to_rect(hwnd, self.work_zones[target_zone], fill_zone=self.single_screen_mode)
        if ok:
            focus_window(hwnd)
            if self.last_hwnd.get(src_zone) == hwnd:
                self._set_armed(src_zone, 0, "")
            self._set_armed(target_zone, hwnd, title)
            self.current_fg_zone = target_zone
            self.current_fg_hwnd = hwnd
            self.scan_visible_windows()
        return ok, title


# ---------------------------------------------------------------------------
# Modern Clean GUI Application (Live View + Settings Tab)
# ---------------------------------------------------------------------------

class BudsFocusApp:
    BG = "#0B0E14"
    SURFACE = "#131824"
    SURFACE_HI = "#1A2233"
    BORDER = "#232D42"
    TEXT = "#F1F5F9"
    MUTED = "#7D8CA3"
    ACCENT_MAIN = "#38BDF8"
    ACCENT_LEFT = "#A78BFA"
    GREEN = "#34D399"
    AMBER = "#FBBF24"
    RED = "#F87171"

    SLOUCH_THRESHOLD_DEG = 25.0
    SLOUCH_HOLD_SEC = 180.0
    SLOUCH_COOLDOWN_SEC = 180.0
    AWAY_TILT_DEG = 40.0
    AWAY_HEAD_DEG = 50.0

    def __init__(self):
        self.cfg = load_config()
        self.root = tk.Tk()
        self.root.title("Buds Focus")
        self.root.geometry("400x410")
        self.root.configure(bg=self.BG)
        self.root.resizable(False, False)

        # Apply Windows 11 dark titlebar if supported
        try:
            self.root.update_idletasks()
            hwnd = user32.GetAncestor(int(self.root.winfo_id()), 2) or int(self.root.winfo_id())
            val = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        except Exception:
            pass

        # State
        self._lock = threading.Lock()
        self._ui_queue = queue.Queue()
        self.live_quat = None
        self.smooth_quat = None
        self.prev_smooth_quat = None
        self.cal_main = None
        self.cal_left = None
        self.upright_ref = None
        self.saved_rel_q = (
            tuple(self.cfg["rel_q"])
            if isinstance(self.cfg.get("rel_q"), list) and len(self.cfg["rel_q"]) == 4
            else None
        )
        self.calibrating_target = None
        self.cal_samples = []
        self.cal_wizard_step = 0  # 0=idle, 1=waiting main, 2=waiting left

        self.paused = False
        self.wear_paused = False
        self.buds_live = False
        self.active_zone = "main"
        self.pending_zone = None
        self.pending_since = 0.0
        self.last_type_time = 0.0
        self.last_click_time = 0.0
        self.last_hotkey_time = {}
        self.blend = 0.0
        self.auto_drift_total_deg = 0.0
        self.last_drift_log = 0.0

        # Left Shift throw state (uses GetLastInputInfo tick delta—zero key polling)
        self.lshift_was_down = False
        self.lshift_start = 0.0
        self.lshift_start_blend = 0.0
        self.lshift_base_tick = 0
        self.lshift_dirty = False
        self.lshift_thrown = False
        self.lshift_armed_logged = False
        self.last_throw_time = 0.0

        # Slouch & Away-Tilt state
        self.slouch_since = None
        self.last_slouch_alert = 0.0
        self.current_tilt_deg = 0.0
        self.away_tilted = False
        self.away_needs_recenter = False
        self.away_logged = False

        # Settings
        self.dwell_var = tk.DoubleVar(value=float(self.cfg.get("dwell", 0.05)))
        self.typing_lock_var = tk.BooleanVar(value=bool(self.cfg.get("typing_lock", True)))
        self.auto_drift_var = tk.BooleanVar(value=bool(self.cfg.get("auto_drift", True)))
        self.shift_throw_var = tk.BooleanVar(value=bool(self.cfg.get("shift_throw", True)))
        self.slouch_guard_var = tk.BooleanVar(value=bool(self.cfg.get("slouch_guard", True)))
        self.move_mouse_var = tk.BooleanVar(value=bool(self.cfg.get("move_mouse", False)))
        self.ontop_var = tk.BooleanVar(value=bool(self.cfg.get("ontop", True)))
        self.log_var = tk.BooleanVar(value=bool(self.cfg.get("logging", True)))
        self.root.attributes("-topmost", self.ontop_var.get())

        self.logger = SessionLogger()
        self.logger.enabled = self.log_var.get()
        self.last_sample_log = 0.0
        self.last_lock_log = 0.0
        self.switch_count = 0
        self.throw_count = 0
        self.session_start = time.time()
        self.current_tab = "live"

        self.tracker = ZoneTracker(
            self._get_own_hwnd,
            on_armed_change=lambda z, t: self.logger.log("armed_change", zone=z, window=t),
        )
        self.logger.log(
            "session_start",
            mode="1-screen-split" if self.tracker.single_screen_mode else "multi-monitor",
            monitors=len(self.tracker.monitors),
            zones=self.tracker.zones,
            has_saved_angle=self.saved_rel_q is not None,
            dwell=self.dwell_var.get(),
        )
        self._build_ui()

        self.tray = SystemTray(
            on_show=lambda: self._ui_queue.put(("show", None)),
            on_recenter=lambda: self._ui_queue.put(("recenter", None)),
            on_pause=lambda: self._ui_queue.put(("pause", None)),
            on_quit=lambda: self._ui_queue.put(("quit", None)),
            on_hotkey=lambda hk_id: self._ui_queue.put(("hotkey", hk_id)),
        )

        self.client = BudsIMUClient(self._on_quat, self._on_status, self._on_busy, self._on_wear)
        self.client.start()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.deiconify()
        self.root.lift()
        self.root.after(16, self._tick)

    def _get_own_hwnd(self) -> int:
        try:
            wid = int(self.root.winfo_id())
            return user32.GetAncestor(wid, 2) or wid
        except Exception:
            return 0

    def _save_prefs(self):
        data = {
            "dwell": round(self.dwell_var.get(), 2),
            "typing_lock": self.typing_lock_var.get(),
            "auto_drift": self.auto_drift_var.get(),
            "shift_throw": self.shift_throw_var.get(),
            "slouch_guard": self.slouch_guard_var.get(),
            "move_mouse": self.move_mouse_var.get(),
            "ontop": self.ontop_var.get(),
            "logging": self.log_var.get(),
        }
        if self.saved_rel_q is not None:
            data["rel_q"] = [round(v, 6) for v in self.saved_rel_q]
        save_config(data)

    def _build_ui(self):
        # Top Header + Segmented Tabs
        top = tk.Frame(self.root, bg=self.BG)
        top.pack(fill="x", padx=18, pady=(14, 6))

        left_hdr = tk.Frame(top, bg=self.BG)
        left_hdr.pack(side="left")
        tk.Label(left_hdr, text="Buds Focus", font=("Segoe UI Semibold", 15), fg=self.TEXT, bg=self.BG).pack(side="left")

        self.pill_lbl = tk.Label(
            left_hdr, text="● Connecting", font=("Segoe UI Semibold", 8),
            fg=self.AMBER, bg=self.SURFACE, padx=8, pady=2
        )
        self.pill_lbl.pack(side="left", padx=(10, 0), pady=(2, 0))

        # Segmented Tab Switcher
        tabs = tk.Frame(top, bg=self.SURFACE, highlightbackground=self.BORDER, highlightthickness=1)
        tabs.pack(side="right")
        self.tab_live_btn = tk.Button(
            tabs, text="Live", command=lambda: self._switch_tab("live"),
            bg=self.SURFACE_HI, fg=self.TEXT, activebackground=self.SURFACE_HI, activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI Semibold", 9), padx=11, pady=3, cursor="hand2"
        )
        self.tab_live_btn.pack(side="left")
        self.tab_set_btn = tk.Button(
            tabs, text="Settings", command=lambda: self._switch_tab("settings"),
            bg=self.SURFACE, fg=self.MUTED, activebackground=self.SURFACE_HI, activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI", 9), padx=10, pady=3, cursor="hand2"
        )
        self.tab_set_btn.pack(side="left")

        # Busy notice banner (no process-killing—plain reminder to close Samsung app)
        self.busy_btn = tk.Button(
            self.root, text="Close Samsung Galaxy Buds app, then click here to Reconnect",
            command=self._reconnect,
            bg="#4C1D24", fg="#FECDD3", activebackground="#6B2430", activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI Semibold", 8), pady=7, cursor="hand2"
        )

        # ---- LIVE TAB ----
        self.live_frame = tk.Frame(self.root, bg=self.BG)
        self.live_frame.pack(fill="both", expand=True, padx=18, pady=(4, 14))

        # Two Mini-Monitor Visual Cards Side-by-Side
        cards_row = tk.Frame(self.live_frame, bg=self.BG)
        cards_row.pack(fill="x", pady=(4, 10))
        cards_row.columnconfigure(0, weight=4)
        cards_row.columnconfigure(1, weight=6)

        self.card_left = tk.Frame(cards_row, bg=self.SURFACE, highlightbackground=self.BORDER, highlightthickness=2)
        self.card_left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        tk.Label(self.card_left, text="LEFT", font=("Segoe UI Semibold", 8), fg=self.ACCENT_LEFT, bg=self.SURFACE, anchor="w").pack(fill="x", padx=12, pady=(10, 2))
        self.left_win_lbl = tk.Label(self.card_left, text=self.tracker.last_title["left"], font=("Segoe UI Semibold", 9), fg=self.TEXT, bg=self.SURFACE, anchor="w")
        self.left_win_lbl.pack(fill="x", padx=12, pady=(0, 12))

        self.card_main = tk.Frame(cards_row, bg=self.SURFACE, highlightbackground=self.ACCENT_MAIN, highlightthickness=2)
        self.card_main.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        mode_tag = "MAIN · SPLIT TEST" if self.tracker.single_screen_mode else "MAIN · WIDESCREEN"
        tk.Label(self.card_main, text=mode_tag, font=("Segoe UI Semibold", 8), fg=self.ACCENT_MAIN, bg=self.SURFACE, anchor="w").pack(fill="x", padx=12, pady=(10, 2))
        self.main_win_lbl = tk.Label(self.card_main, text=self.tracker.last_title["main"], font=("Segoe UI Semibold", 9), fg=self.TEXT, bg=self.SURFACE, anchor="w")
        self.main_win_lbl.pack(fill="x", padx=12, pady=(0, 12))

        # Sleek Direction Gauge Card
        gauge_box = tk.Frame(self.live_frame, bg=self.SURFACE, highlightbackground=self.BORDER, highlightthickness=1)
        gauge_box.pack(fill="x", pady=(0, 10))

        self.active_lbl = tk.Label(
            gauge_box,
            text="Look at Main and press Ctrl+Alt+R" if self.saved_rel_q else "Click Calibrate to start",
            font=("Segoe UI Semibold", 10), fg=self.AMBER, bg=self.SURFACE
        )
        self.active_lbl.pack(fill="x", padx=12, pady=(10, 4))

        self.canvas = tk.Canvas(gauge_box, height=30, bg=self.SURFACE, highlightthickness=0)
        self.canvas.pack(fill="x", padx=14, pady=(0, 6))

        self.posture_lbl = tk.Label(
            gauge_box, text="Posture: upright · Left Shift + flick throws window",
            font=("Segoe UI", 8), fg=self.MUTED, bg=self.SURFACE
        )
        self.posture_lbl.pack(fill="x", padx=12, pady=(0, 10))

        # Primary Action Buttons (Clean, Uncluttered)
        act_row = tk.Frame(self.live_frame, bg=self.BG)
        act_row.pack(fill="x", pady=(2, 8))
        act_row.columnconfigure(0, weight=1)
        act_row.columnconfigure(1, weight=1)

        self.btn_primary_cal = tk.Button(
            act_row, text="Recenter Main" if self.saved_rel_q else "Calibrate Screens",
            command=self._smart_calibrate_or_recenter,
            bg="#0E4A6F", fg=self.TEXT, activebackground="#13608F", activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI Semibold", 10), pady=9, cursor="hand2"
        )
        self.btn_primary_cal.grid(row=0, column=0, sticky="ew", padx=(0, 5))

        self.btn_pause = tk.Button(
            act_row, text="Pause", command=self._toggle_pause,
            bg=self.SURFACE, fg=self.TEXT, activebackground=self.SURFACE_HI, activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI Semibold", 10), pady=9, cursor="hand2"
        )
        self.btn_pause.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        # Bottom Minimal Bar
        bot_row = tk.Frame(self.live_frame, bg=self.BG)
        bot_row.pack(fill="x", side="bottom")
        self.status_lbl = tk.Label(bot_row, text="Starting...", font=("Segoe UI", 8), fg=self.MUTED, bg=self.BG, anchor="w")
        self.status_lbl.pack(side="left", fill="x", expand=True)
        tk.Button(
            bot_row, text="Hide to Tray", command=self._hide_to_tray,
            bg=self.SURFACE, fg=self.TEXT, activebackground=self.SURFACE_HI, activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI", 8), padx=10, pady=4, cursor="hand2"
        ).pack(side="right")

        # ---- SETTINGS TAB ----
        self.settings_frame = tk.Frame(self.root, bg=self.BG)

        s_card = tk.Frame(self.settings_frame, bg=self.SURFACE, highlightbackground=self.BORDER, highlightthickness=1)
        s_card.pack(fill="x", pady=(4, 10))

        dwell_hdr = tk.Frame(s_card, bg=self.SURFACE)
        dwell_hdr.pack(fill="x", padx=12, pady=(10, 2))
        tk.Label(dwell_hdr, text="Switch hold delay", font=("Segoe UI Semibold", 9), fg=self.TEXT, bg=self.SURFACE).pack(side="left")
        self.dwell_lbl = tk.Label(dwell_hdr, text=f"{self.dwell_var.get():.2f} s", font=("Segoe UI Semibold", 9), fg=self.ACCENT_MAIN, bg=self.SURFACE)
        self.dwell_lbl.pack(side="right")

        tk.Scale(
            s_card, from_=0.00, to=0.80, resolution=0.05, orient="horizontal",
            variable=self.dwell_var, showvalue=False, bg=self.SURFACE, fg=self.TEXT,
            troughcolor=self.BG, highlightthickness=0, activebackground=self.ACCENT_MAIN,
            command=self._on_dwell_change
        ).pack(fill="x", padx=12, pady=(0, 6))

        for text, var, cmd in [
            ("Left Shift + quick flick throws window", self.shift_throw_var, self._save_prefs),
            ("Auto-fix drift & snap-recenter on return", self.auto_drift_var, self._save_prefs),
            ("Slouch chime (3 min tilted >25°)", self.slouch_guard_var, self._save_prefs),
            ("Lock focus while actively typing", self.typing_lock_var, self._save_prefs),
            ("Also move mouse cursor on switch", self.move_mouse_var, self._save_prefs),
            ("Keep window on top", self.ontop_var, self._on_ontop_toggle),
            ("Record local debug log", self.log_var, self._toggle_log),
        ]:
            tk.Checkbutton(
                s_card, text=text, variable=var, command=cmd,
                bg=self.SURFACE, fg=self.TEXT, selectcolor=self.BG,
                activebackground=self.SURFACE, activeforeground=self.TEXT,
                font=("Segoe UI", 9), anchor="w"
            ).pack(fill="x", padx=10, pady=1)

        tk.Frame(s_card, height=8, bg=self.SURFACE).pack()

        # Utility Buttons in Settings
        u_row = tk.Frame(self.settings_frame, bg=self.BG)
        u_row.pack(fill="x", pady=(0, 8))
        u_row.columnconfigure(0, weight=1)
        u_row.columnconfigure(1, weight=1)
        tk.Button(
            u_row, text="Recalibrate Both", command=self._start_wizard,
            bg=self.SURFACE, fg=self.TEXT, activebackground=self.SURFACE_HI, activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI Semibold", 9), pady=7, cursor="hand2"
        ).grid(row=0, column=0, sticky="ew", padx=(0, 5))
        tk.Button(
            u_row, text="Reconnect Buds", command=self._reconnect,
            bg=self.SURFACE, fg=self.TEXT, activebackground=self.SURFACE_HI, activeforeground=self.TEXT,
            relief="flat", font=("Segoe UI Semibold", 9), pady=7, cursor="hand2"
        ).grid(row=0, column=1, sticky="ew", padx=(5, 0))

        tk.Label(
            self.settings_frame,
            text="Hotkeys:  Ctrl+Alt+1 Main  ·  Ctrl+Alt+2 Left  ·  Ctrl+Alt+R Recenter\nCtrl+Alt+P Pause  ·  Ctrl+Alt+S Switch without Buds",
            font=("Segoe UI", 8), fg=self.MUTED, bg=self.BG, justify="center"
        ).pack(fill="x", pady=(2, 0))

    def _switch_tab(self, tab: str):
        self.current_tab = tab
        if tab == "live":
            self.settings_frame.pack_forget()
            self.live_frame.pack(fill="both", expand=True, padx=18, pady=(4, 14))
            self.root.geometry("400x410")
            self.tab_live_btn.config(bg=self.SURFACE_HI, fg=self.TEXT, font=("Segoe UI Semibold", 9))
            self.tab_set_btn.config(bg=self.SURFACE, fg=self.MUTED, font=("Segoe UI", 9))
        else:
            self.live_frame.pack_forget()
            self.settings_frame.pack(fill="both", expand=True, padx=18, pady=(4, 14))
            self.root.geometry("400x455")
            self.tab_set_btn.config(bg=self.SURFACE_HI, fg=self.TEXT, font=("Segoe UI Semibold", 9))
            self.tab_live_btn.config(bg=self.SURFACE, fg=self.MUTED, font=("Segoe UI", 9))

    def _start_wizard(self):
        self._switch_tab("live")
        with self._lock:
            self.cal_main = None
            self.cal_left = None
            self.upright_ref = None
        self.cal_wizard_step = 1
        self.btn_primary_cal.config(text="Step 1/2: Set Main", bg="#1D4ED8")
        self.active_lbl.config(text="Look at Main, then click Step 1/2", fg=self.AMBER)

    def _smart_calibrate_or_recenter(self):
        if self.cal_wizard_step == 1:
            self._start_cal("main")
            self.cal_wizard_step = 2
            self.btn_primary_cal.config(text="Step 2/2: Set Left", bg="#6D28D9")
            self.active_lbl.config(text="Now look Left, then click Step 2/2", fg=self.ACCENT_LEFT)
            return
        if self.cal_wizard_step == 2:
            self._start_cal("left")
            self.cal_wizard_step = 0
            self.btn_primary_cal.config(text="Recenter Main", bg="#0E4A6F")
            return
        if self.cal_main is None and self.saved_rel_q is None:
            self._start_wizard()
            return
        self._recenter()

    def _on_dwell_change(self, v):
        self.dwell_lbl.config(text=f"{float(v):.2f} s")
        self._save_prefs()

    def _on_ontop_toggle(self):
        self.root.attributes("-topmost", self.ontop_var.get())
        self._save_prefs()

    def _hide_to_tray(self):
        self.root.withdraw()

    def _show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _on_busy(self, is_busy: bool):
        self._ui_queue.put(("busy", is_busy))

    def _on_wear(self, in_ear: bool):
        self._ui_queue.put(("wear", in_ear))

    def _on_quat(self, q):
        save_needed = False
        log_cal = None
        with self._lock:
            self.live_quat = q
            if self.smooth_quat is None:
                self.smooth_quat = q
            else:
                self.smooth_quat = q_nlerp(self.smooth_quat, q, 0.65)
            if self.calibrating_target is not None:
                self.cal_samples.append(q)
                if len(self.cal_samples) >= 12:
                    avg = q_average(self.cal_samples)
                    target_done = self.calibrating_target
                    if target_done == "main":
                        self.cal_main = avg
                        self.upright_ref = avg
                        if self.cal_left is None and self.saved_rel_q is not None and self.cal_wizard_step == 0:
                            self.cal_left = q_mul(self.cal_main, self.saved_rel_q)
                    else:
                        self.cal_left = avg
                    sep = None
                    if self.cal_main is not None and self.cal_left is not None:
                        sep = round(q_angle_deg(self.cal_main, self.cal_left), 1)
                        self.saved_rel_q = q_mul(q_conj(self.cal_main), self.cal_left)
                        save_needed = True
                    log_cal = (target_done, sep)
                    self.calibrating_target = None
                    self.cal_samples = []
        if log_cal is not None:
            self.logger.log("calibrate", target=log_cal[0], separation_deg=log_cal[1])
        if save_needed:
            self._ui_queue.put(("save_prefs", None))

    def _on_status(self, msg: str):
        self.logger.log("status", msg=msg)
        self._ui_queue.put(("status", msg))

    def _toggle_log(self):
        self.logger.enabled = self.log_var.get()
        self._save_prefs()

    def _start_cal(self, target: str):
        with self._lock:
            if self.live_quat is None:
                self.status_lbl.config(text="No sensor signal yet—make sure Buds are in your ears.")
                return
            self.cal_samples = []
            self.calibrating_target = target
        self.status_lbl.config(text=f"Calibrated {target.upper()} position.")

    def _recenter(self):
        with self._lock:
            if self.smooth_quat is None:
                return
            if self.cal_main is None:
                if self.saved_rel_q is not None:
                    self.cal_main = self.smooth_quat
                    self.upright_ref = self.smooth_quat
                    self.cal_left = q_mul(self.cal_main, self.saved_rel_q)
                    sep = round(q_angle_deg(self.cal_main, self.cal_left), 1)
                    self.logger.log("quick_calibrate", separation_deg=sep)
                    self.status_lbl.config(text=f"Quick-calibrated ({sep}° gap).")
                    self.btn_primary_cal.config(text="Recenter Main", bg="#0E4A6F")
                return
            drift_deg = round(q_angle_deg(self.smooth_quat, self.cal_main), 1)
            delta = q_mul(self.smooth_quat, q_conj(self.cal_main))
            self.cal_main = q_mul(delta, self.cal_main)
            self.upright_ref = self.smooth_quat
            if self.cal_left is not None:
                self.cal_left = q_mul(delta, self.cal_left)
        self.logger.log("recenter", drift_deg=drift_deg)
        self.status_lbl.config(text=f"Recentered (fixed {drift_deg}° drift).")

    def _toggle_pause(self):
        self.paused = not self.paused
        self.logger.log("pause" if self.paused else "resume")
        self.btn_pause.config(
            text="Resume" if self.paused else "Pause",
            bg="#4A2E1B" if self.paused else self.SURFACE,
        )

    def _fallback_switch_screen(self):
        nxt = "left" if self.active_zone == "main" else "main"
        self.active_zone = nxt
        ok = self.tracker.activate(nxt, move_cursor=self.move_mouse_var.get())
        self.switch_count += 1
        self.logger.log("fallback_switch", to_zone=nxt, ok=ok, window=self.tracker.last_title.get(nxt, ""))
        self.tray.set_state(nxt, f"Buds Focus — Active: {nxt.upper()}")
        self.active_lbl.config(
            text=f"ACTIVE: {nxt.upper()} (hotkey)",
            fg=self.ACCENT_LEFT if nxt == "left" else self.ACCENT_MAIN,
        )

    def _reconnect(self):
        self.wear_paused = False
        self.buds_live = False
        self.cal_wizard_step = 0
        self.pill_lbl.config(text="● Connecting", fg=self.AMBER)
        with self._lock:
            self.cal_main = None
            self.cal_left = None
            self.upright_ref = None
            self.live_quat = None
            self.smooth_quat = None
        self.active_lbl.config(
            text="Look at Main and press Ctrl+Alt+R" if self.saved_rel_q else "Click Calibrate to start",
            fg=self.AMBER,
        )
        self.client.stop()
        self.client = BudsIMUClient(self._on_quat, self._on_status, self._on_busy, self._on_wear)
        self.client.start()

    def _handle_hotkey(self, hk_id: int):
        if hk_id == 1:
            self._start_cal("main")
        elif hk_id == 2:
            self._start_cal("left")
        elif hk_id == 3:
            self._recenter()
        elif hk_id == 4:
            self._toggle_pause()
        elif hk_id == 5:
            self._fallback_switch_screen()

    def _update_lshift_state(self, now: float) -> bool:
        if not self.shift_throw_var.get():
            self.lshift_was_down = False
            return False
        down = is_lshift_down()
        if down and not self.lshift_was_down:
            self.lshift_start = now
            self.lshift_start_blend = self.blend
            self.lshift_base_tick = get_last_input_tick()
            self.lshift_dirty = False
            self.lshift_thrown = False
            self.lshift_armed_logged = False
        elif down:
            # After 60ms settle, any new input tick means another key/click was pressed -> disarm
            if not self.lshift_dirty:
                cur_tick = get_last_input_tick()
                if now - self.lshift_start < 0.06:
                    self.lshift_base_tick = cur_tick
                elif cur_tick != self.lshift_base_tick:
                    self.lshift_dirty = True
                    self.logger.log("shift_disarmed", reason="other_input")
        elif self.lshift_was_down:
            if self.lshift_armed_logged and not self.lshift_thrown:
                self.logger.log(
                    "shift_released_no_throw",
                    held_s=round(now - self.lshift_start, 2),
                    delta_blend=round(self.blend - self.lshift_start_blend, 3),
                )
            self.lshift_dirty = False
            self.lshift_thrown = False
            self.lshift_armed_logged = False
        self.lshift_was_down = down
        armed = down and (not self.lshift_dirty) and (not self.lshift_thrown) and (now - self.lshift_start >= 0.06)
        if armed and not self.lshift_armed_logged:
            self.lshift_armed_logged = True
            self.logger.log("shift_armed", start_blend=round(self.lshift_start_blend, 3), active=self.active_zone)
        return armed

    def _check_slouch(self, q, now: float):
        if self.upright_ref is None or self.paused or self.wear_paused:
            self.slouch_since = None
            self.away_tilted = False
            return
        tilt = q_gravity_tilt_deg(q, self.upright_ref)
        self.current_tilt_deg = tilt

        if tilt >= self.AWAY_TILT_DEG:
            self.away_tilted = True
            self.away_needs_recenter = True
            self.slouch_since = None
            if not self.away_logged:
                self.away_logged = True
                self.logger.log("away_start", tilt_deg=round(tilt, 1))
            self.posture_lbl.config(text=f"Away / tilted ({tilt:.0f}°) — auto-recenter armed", fg=self.AMBER)
            return
        elif self.away_tilted and tilt < 22.0:
            self.away_tilted = False
            if self.away_logged:
                self.away_logged = False
                self.logger.log("away_end", tilt_deg=round(tilt, 1))

        if not self.slouch_guard_var.get():
            self.slouch_since = None
            return

        if tilt >= self.SLOUCH_THRESHOLD_DEG:
            if self.slouch_since is None:
                self.slouch_since = now
            held = now - self.slouch_since
            self.posture_lbl.config(text=f"Slouching ({tilt:.0f}°) · {int(held)}s / {int(self.SLOUCH_HOLD_SEC)}s", fg=self.AMBER)
            if held >= self.SLOUCH_HOLD_SEC and (now - self.last_slouch_alert >= self.SLOUCH_COOLDOWN_SEC):
                self.last_slouch_alert = now
                self.slouch_since = now
                play_soft_chime()
                self.logger.log("slouch_alert", tilt_deg=round(tilt, 1))
                self.status_lbl.config(text=f"Posture nudge: tilted {tilt:.0f}° for 3 min.")
        else:
            self.slouch_since = None
            suffix = " · auto-recenter armed" if self.away_needs_recenter else " · Shift + flick throws window"
            self.posture_lbl.config(text=f"Posture: upright ({tilt:.0f}°){suffix}", fg=self.MUTED)

    def _apply_auto_drift(self, q, now: float):
        if not self.auto_drift_var.get() or self.paused or self.wear_paused or self.away_tilted:
            return
        user_interacting = (now - self.last_type_time < 0.6) or (now - self.last_click_time < 0.6)
        if not user_interacting:
            return
        fg_zone = self.tracker.current_fg_zone
        if fg_zone not in ("main", "left"):
            return
        if self.prev_smooth_quat is not None and q_angle_deg(q, self.prev_smooth_quat) > 0.8:
            return

        with self._lock:
            if self.cal_main is None or self.cal_left is None:
                return
            target_q = self.cal_main if fg_zone == "main" else self.cal_left
            other_q = self.cal_left if fg_zone == "main" else self.cal_main
            err_deg = q_angle_deg(q, target_q)
            other_deg = q_angle_deg(q, other_q)

            if self.away_needs_recenter and self.current_tilt_deg < 22.0:
                self.away_needs_recenter = False
                if err_deg >= 3.0:
                    delta = q_mul(q, q_conj(target_q))
                    self.cal_main = q_mul(delta, self.cal_main)
                    self.cal_left = q_mul(delta, self.cal_left)
                    self.auto_drift_total_deg += err_deg
                    self.logger.log("welcome_back_recenter", zone=fg_zone, drift_deg=round(err_deg, 1))
                    self.status_lbl.config(text=f"Auto-recentered on return (fixed {err_deg:.1f}°).")
                return

            if err_deg < 0.4 or err_deg > 18.0 or err_deg >= other_deg:
                return
            delta = q_mul(q, q_conj(target_q))
            step = q_nlerp((0.0, 0.0, 0.0, 1.0), delta, 0.035)
            self.cal_main = q_mul(step, self.cal_main)
            self.cal_left = q_mul(step, self.cal_left)
            step_deg = q_angle_deg((0.0, 0.0, 0.0, 1.0), step)
            self.auto_drift_total_deg += step_deg
            if now - self.last_drift_log >= 5.0:
                self.last_drift_log = now
                self.logger.log(
                    "auto_drift",
                    zone=fg_zone,
                    err_deg=round(err_deg, 1),
                    total_corrected_deg=round(self.auto_drift_total_deg, 1),
                )

    def _drain_ui_queue(self):
        while True:
            try:
                kind, val = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                self.status_lbl.config(text=val)
                if val.startswith("Streaming live"):
                    self.buds_live = True
                    self.pill_lbl.config(text="● Buds Live", fg=self.GREEN)
                elif "Disconnected" in val or "unavailable" in val or "No paired" in val:
                    self.buds_live = False
                    self.pill_lbl.config(text="● Offline", fg=self.RED)
                elif "holding" in val:
                    self.buds_live = False
                    self.pill_lbl.config(text="● Busy", fg=self.AMBER)
            elif kind == "busy":
                if val:
                    self.busy_btn.pack(fill="x", padx=18, pady=(0, 6), before=self.live_frame if self.current_tab == "live" else self.settings_frame)
                else:
                    self.busy_btn.pack_forget()
            elif kind == "wear":
                self.wear_paused = not val
                self.logger.log("wear_on" if val else "wear_off")
                if self.wear_paused:
                    self.status_lbl.config(text="Bud removed—switching paused.")
                    self.pill_lbl.config(text="● Bud Out", fg=self.AMBER)
                    self.tray.set_state("paused", "Buds Focus — Paused (Bud removed)")
                else:
                    self.status_lbl.config(text=f"Streaming live from {self.client.device_name}")
                    self.pill_lbl.config(text="● Buds Live", fg=self.GREEN)
            elif kind == "save_prefs":
                self._save_prefs()
            elif kind == "show":
                self._show_window()
            elif kind == "recenter":
                self._recenter()
            elif kind == "pause":
                self._toggle_pause()
            elif kind == "hotkey":
                self._handle_hotkey(val)
            elif kind == "quit":
                self._on_close()
                return False
        return True

    def _update_screen_cards(self):
        self.left_win_lbl.config(text=self.tracker.last_title["left"])
        self.main_win_lbl.config(text=self.tracker.last_title["main"])
        if self.active_zone == "left":
            self.card_left.config(highlightbackground=self.ACCENT_LEFT)
            self.card_main.config(highlightbackground=self.BORDER)
        else:
            self.card_main.config(highlightbackground=self.ACCENT_MAIN)
            self.card_left.config(highlightbackground=self.BORDER)

    def _tick(self):
        try:
            if not self._drain_ui_queue():
                return
            now = time.time()
            self.tracker.poll_foreground()

            idle_s = get_idle_seconds()
            if idle_s < 0.35:
                self.last_type_time = now
                self.last_click_time = now

            throw_armed = self._update_lshift_state(now)
            self._update_screen_cards()

            with self._lock:
                q = self.smooth_quat
                c_main = self.cal_main
                c_left = self.cal_left

            dwell_progress = 0.0
            if q is not None and c_main is not None and c_left is not None:
                self._check_slouch(q, now)
                self._apply_auto_drift(q, now)
                with self._lock:
                    c_main = self.cal_main
                    c_left = self.cal_left

                d_main = q_angle_deg(q, c_main)
                d_left = q_angle_deg(q, c_left)
                if min(d_main, d_left) >= self.AWAY_HEAD_DEG:
                    self.away_needs_recenter = True
                denom = d_main + d_left
                self.blend = (d_main / denom) if denom > 0.5 else 0.0

                desired = self.active_zone
                if self.active_zone == "main" and self.blend > 0.56:
                    desired = "left"
                elif self.active_zone == "left" and self.blend < 0.44:
                    desired = "main"

                effectively_paused = self.paused or self.wear_paused or self.away_tilted
                typing_blocked = self.typing_lock_var.get() and (now - self.last_type_time < 0.35)

                throw_target = None
                if throw_armed:
                    delta_blend = self.blend - self.lshift_start_blend
                    if delta_blend >= 0.16:
                        throw_target = "left"
                    elif delta_blend <= -0.16:
                        throw_target = "main"

                post_throw_grace = (now - self.last_throw_time) < 0.35

                if effectively_paused:
                    self.pending_zone = None
                    lbl = "PAUSED (Bud out)" if self.wear_paused else ("PAUSED (Tilted away)" if self.away_tilted else "PAUSED")
                    self.active_lbl.config(text=lbl, fg=self.AMBER)
                    self.tray.set_state("paused", f"Buds Focus — {lbl}")
                elif throw_target is not None:
                    ok, title = self.tracker.throw_active_to(throw_target)
                    self.lshift_thrown = True
                    self.last_throw_time = now
                    self.active_zone = throw_target
                    self.pending_zone = None
                    self.throw_count += 1
                    self.logger.log(
                        "window_throw",
                        to_zone=throw_target,
                        ok=ok,
                        window=title[:40],
                        delta_blend=round(self.blend - self.lshift_start_blend, 3),
                    )
                    self.status_lbl.config(text=f"Threw window → {throw_target.upper()}.")
                    self.active_lbl.config(text=f"THREW → {throw_target.upper()}", fg=self.GREEN)
                    self.tray.set_state(throw_target, f"Buds Focus — Active: {throw_target.upper()}")
                elif throw_armed:
                    self.pending_zone = None
                    self.active_lbl.config(text="THROW ARMED — flick head", fg=self.GREEN)
                elif desired != self.active_zone and not typing_blocked and not post_throw_grace:
                    if self.pending_zone != desired:
                        self.pending_zone = desired
                        self.pending_since = now
                    elapsed = now - self.pending_since
                    dwell = self.dwell_var.get()
                    dwell_progress = min(1.0, elapsed / max(0.01, dwell)) if dwell > 0 else 1.0
                    if elapsed >= dwell:
                        prev_zone = self.active_zone
                        self.active_zone = desired
                        self.pending_zone = None
                        ok = self.tracker.activate(self.active_zone, move_cursor=self.move_mouse_var.get())
                        self.switch_count += 1
                        self.logger.log(
                            "switch",
                            from_zone=prev_zone,
                            to_zone=self.active_zone,
                            ok=ok,
                            window=self.tracker.last_title.get(self.active_zone, ""),
                            d_main=round(d_main, 1),
                            d_left=round(d_left, 1),
                            blend=round(self.blend, 3),
                            dwell=round(dwell, 2),
                        )
                    self.active_lbl.config(
                        text=f"Switching to {desired.upper()}...",
                        fg=self.ACCENT_LEFT if desired == "left" else self.ACCENT_MAIN,
                    )
                else:
                    self.pending_zone = None
                    if typing_blocked and desired != self.active_zone:
                        self.active_lbl.config(text=f"{self.active_zone.upper()} (typing lock)", fg=self.AMBER)
                        if now - self.last_lock_log >= 1.5:
                            self.last_lock_log = now
                            self.logger.log("typing_lock_blocked", desired=desired, blend=round(self.blend, 3))
                    else:
                        self.active_lbl.config(
                            text=f"FOCUSED: {self.active_zone.upper()}",
                            fg=self.ACCENT_LEFT if self.active_zone == "left" else self.ACCENT_MAIN,
                        )
                    self.tray.set_state(self.active_zone, f"Buds Focus — Active: {self.active_zone.upper()}")

                if now - self.last_sample_log >= 0.5:
                    self.last_sample_log = now
                    self.logger.log(
                        "sample",
                        active=self.active_zone,
                        d_main=round(d_main, 1),
                        d_left=round(d_left, 1),
                        tilt=round(self.current_tilt_deg, 1),
                        blend=round(self.blend, 3),
                        paused=effectively_paused,
                        away=self.away_needs_recenter,
                        typing_locked=typing_blocked,
                    )
            elif c_main is not None or c_left is not None:
                if self.cal_wizard_step == 0:
                    missing = "LEFT (Ctrl+Alt+2)" if c_left is None else "MAIN (Ctrl+Alt+1)"
                    self.active_lbl.config(text=f"Now set {missing}", fg=self.AMBER)
                self.tray.set_state("idle", "Buds Focus — Calibrating")

            if q is not None:
                self.prev_smooth_quat = q

            self._draw_gauge(dwell_progress)
        except Exception as e:
            self.logger.log("error", where="_tick", msg=str(e), tb=traceback.format_exc()[-400:])

        self.root.after(16, self._tick)

    def _draw_gauge(self, dwell_progress: float):
        c = self.canvas
        w = c.winfo_width() or 336
        c.delete("all")

        # Sleek pill track
        y1, y2 = 10, 20
        c.create_rectangle(4, y1, w - 4, y2, fill=self.BG, outline=self.BORDER, width=1)
        c.create_rectangle(w * 0.44, y1 + 1, w * 0.56, y2 - 1, fill="#1E293B", outline="")

        if self.cal_main is not None and self.cal_left is not None:
            x = max(10, min(w - 10, (1.0 - self.blend) * w))
            color = self.ACCENT_LEFT if self.blend > 0.5 else self.ACCENT_MAIN
            c.create_oval(x - 7, 8, x + 7, 22, fill=color, outline=self.TEXT, width=2)
            if dwell_progress > 0:
                c.create_rectangle(4, 25, 4 + (w - 8) * dwell_progress, 28, fill=self.GREEN, outline="")

    def _on_close(self):
        self._save_prefs()
        self.logger.log(
            "session_end",
            duration_s=round(time.time() - self.session_start, 1),
            switches=self.switch_count,
            throws=self.throw_count,
            auto_drift_deg=round(self.auto_drift_total_deg, 1),
        )
        self.tray.stop()
        self.client.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    BudsFocusApp().run()
