#!/usr/bin/env python3
# SPDX-License-Identifier: LicenseRef-MITNC-1.0
"""
VGN N75 RGB (Evision 320f:5055) Linux 灯效驱动 —— 纯标准库 / hidraw

参考协议实现：
  - kreoctl (MIT, https://github.com/myaumyauverse/kreoctl)        EVision V2 Linux hidraw
  - n75-studio (MIT, https://github.com/ismoilovdevml/n75-studio)  VGN N75 RGB macOS/IOKit
  - OpenRGB EVisionKeyboardController (GPL-2.0)

协议概要（USB 接口 1, Usage Page 0xFF1C, Report ID 0x04, 64 字节）:
  byte 0        Report ID = 0x04
  byte 1..2     16 位小端校验和 = sum(bytes[3..64]) & 0xFFFF
  byte 3        命令
  byte 4        载荷长度 (<= 56)
  byte 5..6     16 位小端配置偏移
  byte 7        应答状态 (0 = OK)
  byte 8..63    载荷

注意：本驱动只控制 RGB 灯效。改键/宏属于未公开的另一套协议，
      不建议凭猜测发包，以免写坏板载配置。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import select
import sys
import time
from typing import Optional

VID = 0x320F
PID = 0x5055
REPORT_LEN = 64
REPORT_ID = 0x04
MAX_PAYLOAD = REPORT_LEN - 8

CMD_BEGIN = 0x01
CMD_END = 0x02
CMD_READ_CAPABILITIES = 0x03
CMD_READ_CONFIG = 0x05
CMD_WRITE_CONFIG = 0x06
CMD_READ_CUSTOM_COLORS = 0x0A
CMD_WRITE_CUSTOM_COLORS = 0x0B
CMD_SEND_DYNAMIC_COLORS = 0x12
CMD_END_DYNAMIC_COLORS = 0x13

OFFSET_CURRENT_PROFILE = 0x00
OFFSET_FIRST_PROFILE = 0x01
PROFILE_STRIDE = 0x40
MAX_PROFILE_INDEX = 2
MODE_BLOCK_LEN = 18

# 灯效字节 -> (kreoctl 名称, N75 Studio 名称, 是否支持 RGB 自定义色, 是否支持彩虹循环)
MODES = {
    "off":        (0x06, "Off",        "Off",        False, False),
    "static":     (0x06, "Normal",     "Solid",      True,  False),
    "ridges":     (0x01, "Corrugated", "Ridges",     True,  True),
    "cloud":      (0x02, "Cloud",      "Cloud",      True,  True),
    "serpentine": (0x03, "Serpentine", "Serpentine", True,  True),
    "spectrum":   (0x04, "Spectrum",   "Spectrum",   False, True),
    "breath":     (0x05, "Breath",     "Breathing",  True,  True),
    "reactive":   (0x07, "Reaction",   "Reactive",   True,  True),
    "ripples":    (0x08, "Ripples",    "Ripples",    True,  True),
    "traverse":   (0x09, "Traverse",   "Traverse",   True,  True),
    "stars":      (0x0A, "Stars",      "Starfield",  True,  True),
    "bloom":      (0x0B, "Flowers",    "Bloom",      True,  True),
    "roll":       (0x0C, "Roll",       "Roll",       True,  True),
    "wave":       (0x0D, "Wave",       "Wave",       True,  True),
    "cartoon":    (0x0E, "Cartoon",    "Cartoon",    True,  True),
    "rain":       (0x0F, "Rain",       "Rain",       True,  True),
    "scan":       (0x10, "Scan",       "Scan",       True,  True),
    "surmount":   (0x11, "Surmount",   "Summit",     True,  True),
    "custom":     (0x14, "Custom",     "Custom",     True,  False),
}
BYTE_TO_MODE = {v[0]: k for k, v in MODES.items() if k != "off"}

PRESET_COLORS = {
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
    "white": (255, 255, 255),
    "cyan": (0, 255, 255),
    "magenta": (255, 0, 255),
    "yellow": (255, 255, 0),
    "orange": (255, 128, 0),
    "purple": (160, 0, 255),
    "pink": (255, 80, 160),
}


def parse_color(value: str) -> tuple[int, int, int]:
    if value in PRESET_COLORS:
        return PRESET_COLORS[value]
    text = value.lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        raise ValueError(f"无法解析颜色: {value!r} (用 #RRGGBB 或预设名)")
    try:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError as exc:
        raise ValueError(f"无法解析颜色: {value!r}") from exc


def compute_checksum(report: bytearray) -> None:
    """16 位小端校验和，覆盖 bytes[3..64]（含命令/长度/偏移/载荷）"""
    total = sum(report[3:]) & 0xFFFF
    report[1] = total & 0xFF
    report[2] = (total >> 8) & 0xFF


def build_report(cmd: int, offset: int = 0, size: int = 0, data: bytes = b"") -> bytes:
    payload = data[:MAX_PAYLOAD]
    report = bytearray(REPORT_LEN)
    report[0] = REPORT_ID
    report[3] = cmd
    report[4] = (size if size else len(payload)) & 0xFF
    report[5] = offset & 0xFF
    report[6] = (offset >> 8) & 0xFF
    report[8:8 + len(payload)] = payload
    compute_checksum(report)
    return bytes(report)


def speed_to_hw(speed: int) -> int:
    """用户 1=最慢 .. 5=最快  ->  固件 5=最慢 .. 0=最快"""
    return 5 - max(1, min(5, speed))


def speed_from_hw(hw: int) -> int:
    return max(1, min(5, 5 - hw))


def direction_to_hw(direction: str) -> int:
    """用户 ltr -> 0, rtl -> 1"""
    if direction not in ("ltr", "rtl"):
        raise ValueError("direction 只能是 ltr 或 rtl")
    return 1 if direction == "rtl" else 0


def direction_from_hw(hw: int) -> str:
    return "rtl" if hw else "ltr"


def encode_mode_block(
    mode: str,
    color: tuple[int, int, int],
    brightness: int,
    speed: int,
    direction: str,
    rainbow: bool,
) -> bytes:
    """18 字节灯效参数块，写在配置偏移 0x01 + profile * 0x40 处"""
    mode_byte, _, _, has_color, has_random = MODES[mode]
    is_off = mode == "off"
    block = bytearray(MODE_BLOCK_LEN)
    block[0] = mode_byte
    block[1] = 0 if is_off else max(0, min(4, brightness))
    block[2] = speed_to_hw(speed)
    block[3] = direction_to_hw(direction)
    block[4] = 0xFF if (rainbow and has_random and not is_off) else 0x00
    if not is_off and (has_color or (rainbow and has_random)):
        block[5], block[6], block[7] = color
    block[8] = 0  # color offset
    return bytes(block)


def decode_mode_block(block: bytes) -> dict:
    """把 18 字节参数块解码成可读状态"""
    if len(block) < MODE_BLOCK_LEN:
        raise ValueError(f"灯效参数块过短: {len(block)}/{MODE_BLOCK_LEN} 字节")
    mode_byte = block[0]
    brightness = min(4, block[1])
    speed = speed_from_hw(block[2])
    direction = direction_from_hw(block[3])
    rainbow = block[4] != 0
    color = (block[5], block[6], block[7])
    if mode_byte == 0x06 and brightness == 0:
        mode = "off"
    else:
        mode = BYTE_TO_MODE.get(mode_byte, f"unknown(0x{mode_byte:02x})")
    return {
        "mode": mode,
        "brightness": brightness,
        "speed": speed,
        "direction": direction,
        "rainbow": rainbow,
        "color": "#{:02x}{:02x}{:02x}".format(*color),
        "raw": block.hex(" "),
    }


class Transport:
    """Linux hidraw 收发后端；也支持注入 mock 做离线测试"""

    def __init__(self, path: str, timeout_ms: int = 250):
        self.path = path
        self.timeout_ms = timeout_ms
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def write_report(self, report: bytes) -> None:
        written = os.write(self.fd, report)
        if written != REPORT_LEN:
            raise OSError(f"短写: {written}/{REPORT_LEN} 字节")

    def read_report(self) -> bytes:
        ready, _, _ = select.select([self.fd], [], [], self.timeout_ms / 1000.0)
        if not ready:
            raise TimeoutError("等待键盘应答超时")
        data = os.read(self.fd, REPORT_LEN)
        if len(data) != REPORT_LEN:
            raise OSError(f"短读: {len(data)}/{REPORT_LEN} 字节")
        return data

    def transact(self, report: bytes, expect_ack: bool = True) -> bytes:
        self.write_report(report)
        if not expect_ack:
            return report
        reply = self.read_report()
        if reply[0] != REPORT_ID or reply[3] != report[3] or reply[5:7] != report[5:7]:
            raise OSError(
                f"应答不匹配: 请求 cmd=0x{report[3]:02x} off={report[5:7].hex()}, "
                f"收到 cmd=0x{reply[3]:02x} off={reply[5:7].hex()}"
            )
        if reply[7] != 0:
            raise OSError(f"键盘拒绝命令 0x{report[3]:02x}, status=0x{reply[7]:02x}")
        return reply


class MockTransport:
    """离线协议自测用的内存后端，模拟键盘回显与配置存储"""

    def __init__(self):
        self.config = bytearray(0x100)
        self.config[0] = 0
        self.written: list[bytes] = []

    def close(self) -> None:
        pass

    def transact(self, report: bytes, expect_ack: bool = True) -> bytes:
        assert len(report) == REPORT_LEN
        assert report[0] == REPORT_ID
        expected = sum(report[3:]) & 0xFFFF
        assert report[1] == (expected & 0xFF) and report[2] == (expected >> 8), "校验和错误"
        self.written.append(report)
        reply = bytearray(report)
        reply[7] = 0
        cmd, size, offset = report[3], report[4], report[5] | (report[6] << 8)
        if cmd == CMD_READ_CONFIG:
            reply[8:8 + size] = self.config[offset:offset + size]
        elif cmd == CMD_WRITE_CONFIG:
            self.config[offset:offset + size] = report[8:8 + size]
        return bytes(reply)


class N75Keyboard:
    def __init__(self, transport, delay_ms: float = 15):
        self.tr = transport
        self.delay = delay_ms / 1000.0

    def _send(self, cmd: int, offset: int = 0, size: int = 0, data: bytes = b"") -> bytes:
        time.sleep(self.delay)
        reply = self.tr.transact(build_report(cmd, offset, size, data))
        if len(reply) != REPORT_LEN:
            raise OSError(f"短应答: {len(reply)}/{REPORT_LEN} 字节 (cmd=0x{cmd:02x})")
        return reply

    def begin(self) -> None:
        self._send(CMD_BEGIN)

    def end(self) -> None:
        self._send(CMD_END)

    def read_capabilities(self) -> bytes:
        self.begin()
        reply = self._send(CMD_READ_CAPABILITIES, 0, 56)
        self.end()
        return reply[8:8 + reply[4]]

    def get_active_profile(self) -> int:
        self.begin()
        reply = self._send(CMD_READ_CONFIG, OFFSET_CURRENT_PROFILE, 1)
        self.end()
        profile = reply[8]
        return profile if profile <= MAX_PROFILE_INDEX else 0

    def read_status(self) -> dict:
        profile = self.get_active_profile()
        offset = OFFSET_FIRST_PROFILE + profile * PROFILE_STRIDE
        self.begin()
        reply = self._send(CMD_READ_CONFIG, offset, MODE_BLOCK_LEN)
        self.end()
        payload = reply[8:8 + reply[4]]
        if len(payload) < MODE_BLOCK_LEN:
            raise OSError(f"短应答: 灯效参数块 {len(payload)}/{MODE_BLOCK_LEN} 字节")
        status = decode_mode_block(payload)
        status["profile"] = profile
        return status

    def apply_lighting(
        self,
        mode: str,
        color: tuple[int, int, int],
        brightness: int,
        speed: int,
        direction: str,
        rainbow: bool,
        profile: Optional[int] = None,
    ) -> dict:
        if mode not in MODES:
            raise ValueError(f"未知灯效: {mode}")
        block = encode_mode_block(mode, color, brightness, speed, direction, rainbow)
        target = self.get_active_profile() if profile is None else profile
        if target > MAX_PROFILE_INDEX:
            target = 0
        self.begin()
        # 先设置当前 profile 索引，再写该 profile 的 18 字节灯效块
        self._send(CMD_WRITE_CONFIG, OFFSET_CURRENT_PROFILE, 1, bytes([target]))
        self._send(CMD_WRITE_CONFIG, OFFSET_FIRST_PROFILE + target * PROFILE_STRIDE, len(block), block)
        self.end()
        return {"profile": target, "mode": mode, "block": block.hex(" ")}


def _read_report_descriptor(name: str) -> Optional[bytes]:
    """读取 /sys/class/hidraw/hidrawN 的 HID 报告描述符；读不到返回 None"""
    path = f"/sys/class/hidraw/{name}/device/report_descriptor"
    try:
        with open(path, "rb") as fp:
            return fp.read()
    except OSError:
        return None


def _iter_hid_items(raw: bytes):
    """遍历 HID 报告描述符的条目，产出 (type, tag, data)；type: 0=Main 1=Global 2=Local"""
    i = 0
    total = len(raw)
    while i < total:
        prefix = raw[i]
        if prefix == 0xFE:  # long item: 0xFE size tag data...
            if i + 3 > total:
                return
            i += 3 + raw[i + 1]
            continue
        size = prefix & 0x03
        if size == 3:
            size = 4
        item_type = (prefix >> 2) & 0x03
        tag = (prefix >> 4) & 0x0F
        data = raw[i + 1:i + 1 + size]
        if len(data) < size:
            return
        yield item_type, tag, data
        i += 1 + size


def descriptor_has_lighting_interface(raw: bytes) -> bool:
    """HID 报告描述符里是否有 Usage Page 0xFF1C 的集合并带 Report ID 0x04"""
    usage_page = 0
    report_id = 0
    globals_stack: list[tuple[int, int]] = []
    collections: list[dict] = []
    for item_type, tag, data in _iter_hid_items(raw):
        value = int.from_bytes(data, "little") if data else 0
        if item_type == 1:  # Global
            if tag == 0x0:  # Usage Page
                usage_page = value
            elif tag == 0x8:  # Report ID
                report_id = value
                if collections:
                    collections[-1]["report_ids"].add(value)
            elif tag == 0xA:  # Push
                globals_stack.append((usage_page, report_id))
            elif tag == 0xB and globals_stack:  # Pop
                usage_page, report_id = globals_stack.pop()
        elif item_type == 0:  # Main
            if tag == 0xA:  # Collection
                collections.append({"vendor": usage_page == 0xFF1C, "report_ids": set()})
            elif tag == 0xC and collections:  # End Collection
                collection = collections.pop()
                if collection["vendor"] and 0x04 in collection["report_ids"]:
                    return True
    return False


def find_devices() -> list[dict]:
    """扫描 /sys/class/hidraw，按 VID/PID 与 HID 报告描述符找出 VGN N75 RGB 的灯效控制接口"""
    results = []
    for sysfs in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent_path = os.path.join(sysfs, "device", "uevent")
        try:
            with open(uevent_path, encoding="utf-8") as fp:
                uevent = dict(
                    line.split("=", 1) for line in fp.read().splitlines() if "=" in line
                )
        except OSError:
            continue
        hid_id = uevent.get("HID_ID", "")
        # HID_ID = BUS(4):VID(4):PID(4)
        parts = hid_id.split(":")
        if len(parts) != 3:
            continue
        try:
            vid, pid = int(parts[1], 16), int(parts[2], 16)
        except ValueError:
            continue
        if (vid, pid) != (VID, PID):
            continue
        name = os.path.basename(sysfs)
        dev_path = f"/dev/{name}"
        phys = uevent.get("HID_PHYS", "")
        descriptor = _read_report_descriptor(name)
        results.append({
            "name": name,
            "path": dev_path,
            "phys": phys,
            "exists": os.path.exists(dev_path),
            "writable": os.access(dev_path, os.W_OK) if os.path.exists(dev_path) else False,
            # 主判据：HID 报告描述符里出现 Usage Page 0xFF1C + Report ID 0x04
            "is_vendor_iface": descriptor is not None and descriptor_has_lighting_interface(descriptor),
            "descriptor_ok": descriptor is not None,
            # 仅作辅助线索，不参与接口判定
            "phys_hint": phys.endswith("input1"),
        })
    return results


def pick_vendor_device(devices: list[dict], explicit: Optional[str] = None) -> str:
    if explicit:
        if not os.path.exists(explicit):
            raise OSError(f"设备节点不存在: {explicit}")
        return explicit
    candidates = [d for d in devices if d["is_vendor_iface"]]
    if not candidates:
        hint_paths = [d["path"] for d in devices if d.get("phys_hint")]
        detail = ""
        if hint_paths:
            detail = "；phys 提示 " + ", ".join(hint_paths) + " 是 input1，但报告描述符不含灯效接口"
        raise OSError(
            "未找到 VGN N75 RGB 灯效控制接口（Usage Page 0xFF1C / Report ID 0x04）"
            + detail
            + "。请确认键盘以 USB 有线模式连接，并已加载 hid-generic 驱动。"
        )
    for dev in candidates:
        if dev["writable"]:
            return dev["path"]
    if not any(d["exists"] for d in candidates):
        raise OSError(
            "检测到键盘的 hidraw 接口，但 /dev/hidrawN 节点在当前环境不可访问: "
            + ", ".join(d["path"] for d in candidates)
            + "\n请在宿主机普通终端运行（当前执行环境可能隔离了 /dev），"
            "或安装 99-vgn-n75.rules 并重新插拔键盘。"
        )
    raise OSError(
        "找到设备但无写权限: " + ", ".join(d["path"] for d in candidates)
        + "\n请安装随附的 99-vgn-n75.rules udev 规则并重新插拔键盘，"
        "或临时使用 sudo 运行。"
    )


def self_test() -> None:
    """离线验证协议帧、校验和、灯效编解码、BYTE_TO_MODE 与短应答边界，无需硬件"""
    mock = MockTransport()
    kb = N75Keyboard(mock, delay_ms=0)

    # 1) BEGIN / WRITE_CONFIG / END 帧格式
    req = build_report(CMD_WRITE_CONFIG, 0x41, 3, b"\x06\x04\x02")
    assert req[0] == 0x04 and req[3] == 0x06 and req[4] == 3
    assert req[5:7] == b"\x41\x00" and req[8:11] == b"\x06\x04\x02"
    assert req[1] == (sum(req[3:]) & 0xFF) and req[2] == ((sum(req[3:]) >> 8) & 0xFF)

    # 2) BYTE_TO_MODE 长度与一一对应
    assert len(BYTE_TO_MODE) == len(MODES) - 1, (
        f"BYTE_TO_MODE 应有 {len(MODES) - 1} 项，实际 {len(BYTE_TO_MODE)} 项"
    )
    seen_bytes: dict[int, str] = {}
    for name, (byte, *_rest) in MODES.items():
        if name == "off":
            continue
        assert byte not in seen_bytes, f"灯效字节 0x{byte:02X} 重复: {seen_bytes[byte]} / {name}"
        seen_bytes[byte] = name
        assert BYTE_TO_MODE.get(byte) == name, f"BYTE_TO_MODE[0x{byte:02X}] 应为 {name}"

    # 3) 所有灯效参数块往返
    test_color = (255, 0, 128)
    for name in MODES:
        _, _, _, has_color, has_random = MODES[name]
        block = encode_mode_block(name, test_color, 3, 2, "rtl", True)
        assert len(block) == MODE_BLOCK_LEN, f"{name}: 参数块长度 {len(block)}"
        decoded = decode_mode_block(block)
        assert decoded["speed"] == 2 and decoded["direction"] == "rtl", name
        if name == "off":
            assert decoded["mode"] == "off" and decoded["brightness"] == 0, name
            assert decoded["rainbow"] is False and decoded["color"] == "#000000", name
        else:
            assert decoded["mode"] == name, name
            assert decoded["brightness"] == 3, name
            assert decoded["rainbow"] is has_random, name
            expect_color = "#ff0080" if (has_color or has_random) else "#000000"
            assert decoded["color"] == expect_color, name
        if name == "spectrum":
            no_rainbow = decode_mode_block(encode_mode_block(name, test_color, 3, 2, "ltr", False))
            assert no_rainbow["color"] == "#000000" and no_rainbow["rainbow"] is False

    # 4) 完整下发流程 + 状态回读
    result = kb.apply_lighting("wave", (0, 200, 255), 4, 5, "ltr", True)
    assert result["profile"] == 0
    assert [r[3] for r in mock.written] == [CMD_BEGIN, CMD_READ_CONFIG, CMD_END,
                                             CMD_BEGIN, CMD_WRITE_CONFIG, CMD_WRITE_CONFIG, CMD_END]
    status = kb.read_status()
    assert status["mode"] == "wave"
    assert status["brightness"] == 4 and status["speed"] == 5
    assert status["direction"] == "ltr" and status["color"] == "#00c8ff"
    assert status["rainbow"] is True

    # 5) 关灯 = Static + brightness 0
    kb.apply_lighting("off", (0, 0, 0), 0, 3, "ltr", False)
    assert kb.read_status()["mode"] == "off"

    # 6) 短应答 / 短参数块的边界检查
    class ShortReplyTransport:
        def transact(self, report: bytes, expect_ack: bool = True) -> bytes:
            return report[:7]

    try:
        N75Keyboard(ShortReplyTransport(), delay_ms=0).get_active_profile()
        raise AssertionError("短应答应当抛出 OSError")
    except OSError as exc:
        assert "短应答" in str(exc), str(exc)

    try:
        decode_mode_block(b"\x06\x04")
        raise AssertionError("短参数块应当抛出 ValueError")
    except ValueError as exc:
        assert "过短" in str(exc), str(exc)

    print(
        f"PASS: 帧结构 / 校验和 / {len(MODES)} 种灯效往返 / BYTE_TO_MODE / "
        "事务序列 / 状态回读 / 短应答边界 全部通过"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="vgn_n75.py",
        description="VGN N75 RGB (Evision 320f:5055) Linux 灯效控制",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例:
  sudo python3 vgn_n75.py --list                     查看设备与权限
  python3 vgn_n75.py --status                        读取当前灯效
  python3 vgn_n75.py --mode static --color '#00ff88' 常亮青绿色
  python3 vgn_n75.py --mode breath --color red --speed 4 --brightness 3
  python3 vgn_n75.py --mode wave --rainbow --direction rtl
  python3 vgn_n75.py --off                           关灯
  python3 vgn_n75.py --self-test                     离线协议自测(无需硬件)

灯效: """ + ", ".join(MODES.keys()) + """
颜色: #RRGGBB 或 """ + ", ".join(PRESET_COLORS.keys()),
    )
    parser.add_argument("-d", "--device", help="手动指定 /dev/hidrawN")
    parser.add_argument("--list", action="store_true", help="列出检测到的设备与权限")
    parser.add_argument("--status", action="store_true", help="读取并打印当前灯效设置")
    parser.add_argument("--capabilities", action="store_true", help="读取固件能力报告")
    parser.add_argument("--mode", choices=MODES.keys(), help="设置灯效")
    parser.add_argument("--color", default="#ff0000", help="灯效颜色 (默认 #ff0000)")
    parser.add_argument("--brightness", type=int, default=4, choices=range(0, 5), metavar="0-4")
    parser.add_argument("--speed", type=int, default=3, choices=range(1, 6), metavar="1-5")
    parser.add_argument("--direction", choices=("ltr", "rtl"), default="ltr")
    parser.add_argument("--rainbow", action="store_true", help="彩虹/随机色循环")
    parser.add_argument("--profile", type=int, choices=range(0, 3), help="指定板载配置 0-2")
    parser.add_argument("--off", action="store_true", help="关灯 (等价于 --mode off)")
    parser.add_argument("--backup", metavar="FILE", help="把当前灯效设置保存为 JSON")
    parser.add_argument("--restore", metavar="FILE", help="从 JSON 恢复灯效设置")
    parser.add_argument("--self-test", action="store_true", help="离线协议自测")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return 0

    devices = find_devices()
    if args.list:
        if not devices:
            print("未检测到 VGN N75 RGB (320f:5055)")
            return 1
        for dev in devices:
            role = "灯效控制接口" if dev["is_vendor_iface"] else "输入接口"
            perm = "可读写" if dev["writable"] else ("需权限" if dev["exists"] else "节点不存在")
            print(f"{dev['path']:16} {role:14} {perm:8} {dev['phys']}")
        return 0

    action = any([args.status, args.capabilities, args.mode, args.off, args.backup, args.restore])
    if not action:
        parser.print_help()
        return 0

    try:
        path = pick_vendor_device(devices, args.device)
        transport = Transport(path)
    except OSError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1

    try:
        kb = N75Keyboard(transport)
        if args.capabilities:
            print("Capabilities:", kb.read_capabilities().hex(" "))
        if args.status:
            print(json.dumps(kb.read_status(), ensure_ascii=False, indent=2))
        if args.backup:
            state = kb.read_status()
            with open(args.backup, "w", encoding="utf-8") as fp:
                json.dump(state, fp, ensure_ascii=False, indent=2)
            print(f"已备份到 {args.backup}")
        if args.restore:
            with open(args.restore, encoding="utf-8") as fp:
                state = json.load(fp)
            res = kb.apply_lighting(
                mode=state["mode"],
                color=parse_color(state["color"]),
                brightness=state["brightness"],
                speed=state["speed"],
                direction=state["direction"],
                rainbow=state["rainbow"],
                profile=state.get("profile"),
            )
            print("已恢复:", json.dumps(res, ensure_ascii=False))
        if args.off or args.mode:
            mode = "off" if args.off else args.mode
            res = kb.apply_lighting(
                mode=mode,
                color=parse_color(args.color),
                brightness=args.brightness,
                speed=args.speed,
                direction=args.direction,
                rainbow=args.rainbow,
                profile=args.profile,
            )
            print("已应用:", json.dumps(res, ensure_ascii=False))
    except (OSError, TimeoutError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    finally:
        transport.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
