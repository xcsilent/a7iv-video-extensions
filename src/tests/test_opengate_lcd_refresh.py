"""Execute original CP LCD message translation and auto-layout dispatch offline.

Transport/logging and valid-active-LCD context are fixtures. No hardware/display
emulation; success does not prove a changed LCD picture or command completion.
"""
from hashlib import sha256
from pathlib import Path
import json
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_SP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/memdbg"))
from refresh_opengate_lcd import PAYLOAD

RAW = (ROOT / "build/official/extracted/nflasha8/CPAPP-B.BIN").read_bytes()
assert sha256(RAW).hexdigest() == "7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b"
RAM, STOP, STACK = 0x2000000, 0x200F000, 0x2008000


def machine():
    m = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    m.mem_map(0x108000, 0x1000000)
    m.mem_write(0x108000, RAW)
    m.mem_map(RAM, 0x10000)
    m.reg_write(UC_ARM_REG_SP, STACK)
    m.reg_write(UC_ARM_REG_LR, STOP | 1)
    return m


def ret(m, value=0):
    m.reg_write(UC_ARM_REG_R0, value)
    m.reg_write(UC_ARM_REG_PC, m.reg_read(UC_ARM_REG_LR))


def verify_translation():
    m = machine()
    m.mem_write(RAM + 0x1000, PAYLOAD)
    m.reg_write(UC_ARM_REG_R0, RAM + 0x1000)
    captured = []

    def hook(mu, pc, size, data):
        if pc in (0x609B06, 0x609B50):
            ret(mu)
        elif pc == 0x609D0A:
            raise AssertionError("Native CP parameter validation rejected the request")
        elif pc == 0x609DB0:
            assert mu.reg_read(UC_ARM_REG_R0) == 0x9059000E
            assert mu.reg_read(UC_ARM_REG_R2) == 40
            captured.append(bytes(mu.mem_read(mu.reg_read(UC_ARM_REG_R1), 40)))
            ret(mu)
    m.hook_add(UC_HOOK_CODE, hook)
    m.emu_start(0x1BBD0D, STOP, count=4000)
    assert m.reg_read(UC_ARM_REG_PC) == STOP and m.reg_read(UC_ARM_REG_R0) == 0
    assert len(captured) == 1
    translated = captured[0]
    assert translated[:8] == struct.pack("<2I", 0x03052001, 0x00010028)
    assert translated[8:] == PAYLOAD[8:]
    return translated


def verify_auto_dispatch(internal):
    m = machine()
    msg, obj, channel = RAM + 0x1000, RAM + 0x2000, RAM + 0x3000
    msg_vt, obj_vt, channel_vt, stub = RAM + 0x4000, RAM + 0x5000, RAM + 0x6000, RAM + 0x7000
    for ptr, vt in ((msg, msg_vt), (obj, obj_vt), (channel, channel_vt)):
        m.mem_write(ptr, struct.pack("<I", vt))
    m.mem_write(RAM + 0x800, internal)
    actions = {}

    def virtual(vt, off, action):
        addr = stub + len(actions) * 4
        m.mem_write(vt + off, struct.pack("<I", addr | 1))
        m.mem_write(addr, bytes.fromhex("7047"))
        actions[addr] = action
    virtual(msg_vt, 8, lambda mu: ret(mu, RAM + 0x808))
    virtual(msg_vt, 44, lambda mu: ret(mu, channel))
    virtual(channel_vt, 24, lambda mu: ret(mu, 1))
    auto_modes = []
    virtual(obj_vt, 1012, lambda mu: (auto_modes.append(mu.reg_read(UC_ARM_REG_R1)), ret(mu)))
    virtual(obj_vt, 1116, lambda mu: ret(mu))
    computed = []

    def hook(mu, pc, size, data):
        if pc in actions:
            actions[pc](mu)
        elif pc == 0x1E4ABC:  # valid LCD channel fixture
            mu.mem_write(mu.reg_read(UC_ARM_REG_R1), struct.pack("<I", 1))
            ret(mu)
        elif pc == 0x627F9E:  # active preview source fixture
            ret(mu, 1)
        elif pc == 0x628004:
            computed.append(mu.reg_read(UC_ARM_REG_R1))
            ret(mu)
        elif pc == 0x62821E:
            ret(mu)
    m.hook_add(UC_HOOK_CODE, hook)
    m.reg_write(UC_ARM_REG_R0, 0)
    m.reg_write(UC_ARM_REG_R1, msg)
    m.reg_write(UC_ARM_REG_R2, obj)
    m.emu_start(0x627C51, STOP, count=1000)
    assert m.reg_read(UC_ARM_REG_PC) == STOP
    assert auto_modes == [1] and computed == [1]
    return {"native_auto_mode": auto_modes, "recompute_channels": computed}


if __name__ == "__main__":
    translated = verify_translation()
    print(json.dumps({"payload": PAYLOAD.hex(), "cp_vdf_payload": translated.hex(),
                      "native_sender": "0x1BBD0C", "native_auto_handler": "0x627C50",
                      "dispatch": verify_auto_dispatch(translated),
                      "physical_display_verified": False}, indent=2))
