import ctypes
import math
import os
import socket
import struct
import sys
import threading
import time
from ctypes import wintypes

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
    49082, 36825, 40952, 28183, 32310, 20053, 24180, 11923, 16050, 3793, 7920
]


def crc16_ccitt(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = (CRC16_TAB[((crc >> 8) ^ b) & 0xFF] ^ (crc << 8)) & 0xFFFF
    return crc


def build_packet(msg_id: int, payload: bytes = b"") -> bytes:
    size = 1 + len(payload) + 2  # id + payload + crc
    header = bytes([0xFD, size & 0xFF, (size >> 8) & 0x03, msg_id])
    crc_data = bytes([msg_id]) + payload
    crc = crc16_ccitt(crc_data)
    return header + payload + bytes([crc & 0xFF, (crc >> 8) & 0xFF, 0xDD])


def quat_to_euler_deg(x, y, z, w):
    # Roll (x-axis)
    sinr_cosp = 2.0 * (w * x + y * z)
    cosr_cosp = 1.0 - 2.0 * (x * x + y * y)
    roll = math.degrees(math.atan2(sinr_cosp, cosr_cosp))
    # Pitch (y-axis)
    sinp = 2.0 * (w * y - z * x)
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, sinp))))
    # Yaw (z-axis)
    siny_cosp = 2.0 * (w * z + x * y)
    cosy_cosp = 1.0 - 2.0 * (y * y + z * z)
    yaw = math.degrees(math.atan2(siny_cosp, cosy_cosp))
    return yaw, pitch, roll


def find_rfcomm_channel(mac: str, uuid_str: str) -> int | None:
    """Use Winsock WSALookupServiceBeginW to resolve Bluetooth SDP RFCOMM port for a UUID."""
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

    # Ensure Winsock initialized
    wsa_data = ctypes.create_string_buffer(408)
    ws2.WSAStartup(0x0202, wsa_data)

    guid = GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p(uuid_str), ctypes.byref(guid))

    qs = WSAQUERYSETW()
    qs.dwSize = ctypes.sizeof(WSAQUERYSETW)
    qs.dwNameSpace = 16  # NS_BTH
    qs.lpServiceClassId = ctypes.pointer(guid)
    qs.lpszContext = f"({mac})"

    LUP_FLUSHCACHE = 0x1000
    LUP_RETURN_ADDR = 0x0100
    LUP_RETURN_NAME = 0x0010

    handle = wintypes.HANDLE()
    res = ws2.WSALookupServiceBeginW(
        ctypes.byref(qs),
        LUP_RETURN_ADDR | LUP_RETURN_NAME,
        ctypes.byref(handle),
    )
    if res != 0:
        err = ws2.WSAGetLastError()
        print(f"SDP lookup begin failed (err={err}), trying with LUP_FLUSHCACHE...")
        res = ws2.WSALookupServiceBeginW(
            ctypes.byref(qs),
            LUP_FLUSHCACHE | LUP_RETURN_ADDR | LUP_RETURN_NAME,
            ctypes.byref(handle),
        )
        if res != 0:
            print(f"SDP lookup failed (err={ws2.WSAGetLastError()})")
            return None

    try:
        buf_size = wintypes.DWORD(8192)
        buf = ctypes.create_string_buffer(buf_size.value)
        while True:
            r = ws2.WSALookupServiceNextW(
                handle,
                LUP_RETURN_ADDR | LUP_RETURN_NAME,
                ctypes.byref(buf_size),
                buf,
            )
            if r != 0:
                break
            out = ctypes.cast(buf, ctypes.POINTER(WSAQUERYSETW)).contents
            if out.dwNumberOfCsAddrs > 0 and out.lpcsaBuffer:
                remote = out.lpcsaBuffer[0].RemoteAddr
                if remote.lpSockaddr:
                    sa = ctypes.cast(remote.lpSockaddr, ctypes.POINTER(SOCKADDR_BTH)).contents
                    print(f"Found service '{out.lpszServiceInstanceName}' on RFCOMM port {sa.port}")
                    return sa.port
    finally:
        ws2.WSALookupServiceEnd(handle)
    return None


def main():
    mac = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("BUDS_MAC", "")).strip()
    if not mac:
        print("Usage: python probe_buds.py <BLUETOOTH_MAC>  (or set BUDS_MAC env var)")
        sys.exit(1)

    print(f"Looking up GEARMANAGER service on {mac}...")
    port = find_rfcomm_channel(mac, GEARMANAGER_UUID)
    if port is None:
        print("Could not resolve RFCOMM port via SDP.")
        sys.exit(1)

    print(f"Connecting RFCOMM to {mac} port {port}...")
    sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    sock.settimeout(5.0)
    try:
        sock.connect((mac, port))
    except OSError as e:
        print(f"Connect failed: {e}")
        sys.exit(1)

    print("Connected! Listening for initial packets and enabling spatial audio...")

    stop_event = threading.Event()
    spatial_packets = 0

    def keep_alive():
        while not stop_event.is_set():
            time.sleep(2.0)
            if stop_event.is_set():
                break
            try:
                sock.send(build_packet(195, bytes([4])))
            except OSError:
                break

    def parse_stream(buf: bytearray):
        nonlocal spatial_packets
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
            total = 1 + 2 + size + 1  # SOM + 2-byte header + (id + payload + crc) + EOM
            if len(buf) < total:
                return
            pkt = bytes(buf[:total])
            del buf[:total]
            if pkt[-1] != 0xDD:
                continue
            msg_id = pkt[3]
            payload = pkt[4:-3]
            if msg_id == 195:
                print(f"[SPATIAL_CONTROL] cid={list(payload)}")
            elif msg_id == 194:
                if len(payload) >= 1:
                    ev = payload[0]
                    if ev == 32 and len(payload) >= 9:
                        spatial_packets += 1
                        qx, qy, qz, qw = struct.unpack("<hhhh", payload[1:9])
                        yaw, pitch, roll = quat_to_euler_deg(
                            qx / 10000.0, qy / 10000.0, qz / 10000.0, qw / 10000.0
                        )
                        if spatial_packets <= 15 or spatial_packets % 10 == 0:
                            print(
                                f"[IMU #{spatial_packets}] yaw={yaw:6.1f}°  pitch={pitch:6.1f}°  roll={roll:6.1f}°"
                            )
                    else:
                        print(f"[SPATIAL_DATA] event={ev} len={len(payload)} hex={payload.hex()}")
            else:
                print(f"[MSG id={msg_id} (0x{msg_id:02X})] len={len(payload)}")

    # Enable spatial audio (124 = 0x7C) and attach spatial control (195 = 0xC3, cid=0)
    sock.send(build_packet(124, bytes([1])))
    time.sleep(0.1)
    sock.send(build_packet(195, bytes([0])))

    ka_thread = threading.Thread(target=keep_alive, daemon=True)
    ka_thread.start()

    buf = bytearray()
    start = time.time()
    try:
        while time.time() - start < 8.0:
            try:
                chunk = sock.recv(1024)
                if not chunk:
                    print("Socket closed by remote.")
                    break
                buf.extend(chunk)
                parse_stream(buf)
            except socket.timeout:
                continue
    finally:
        stop_event.set()
        try:
            sock.send(build_packet(195, bytes([1])))
            sock.send(build_packet(124, bytes([0])))
        except OSError:
            pass
        sock.close()

    print(f"Done. Total IMU packets received: {spatial_packets}")


if __name__ == "__main__":
    main()
