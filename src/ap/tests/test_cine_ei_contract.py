"""Characterize official 6.02 Cine EI contracts; no firmware or camera writes.

Runs original instructions. External model locks/getters and the CP gain driver
are mocked; this proves software contracts, not sensor ISO or pixel behavior.
"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_ARCH_ARM64, UC_MODE_THUMB, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R8, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC
from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_SP, UC_ARM64_REG_X30, UC_ARM64_REG_PC

ROOT = Path(__file__).resolve().parents[4]
AP = ROOT / 'build/official/extracted/nflasha15/lib/appFw.so'
CP = ROOT / 'build/official/extracted/nflasha8/CPAPP-B.BIN'
EI_VALUES = (160, 200, 250, 320, 400, 500, 640, 800, 1000, 1250,
             1600, 2000, 2500, 3200, 4000, 5000, 6400, 8000, 10000,
             12800, 16000, 20000, 25600, 32000, 40000, 51200)


def put(mu, addr, *words):
    mu.mem_write(addr, struct.pack('<' + 'I' * len(words), *words))


def word(mu, addr):
    return struct.unpack('<I', mu.mem_read(addr, 4))[0]


def check_ap(raw):
    mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    # Map only PT_LOAD file bytes containing executed functions and mocked callees.
    elf = ELFFile(BytesIO(raw))
    pages = (0x2E8E000, 0x35E7000, 0x2EE7000, 0x2EE6000, 0x2907000, 0x364B000)
    for page in pages:
        mu.mem_map(page, 0x1000)
        segment = next(s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD'
                       and s['p_vaddr'] <= page < s['p_vaddr'] + s['p_filesz'])
        off = segment['p_offset'] + page - segment['p_vaddr']
        mu.mem_write(page, raw[off:off + 0x1000])
    mu.mem_map(0x10000000, 0x10000)
    stop, cell = 0x1000F000, 0x10000100
    calls = []

    def hook(uc, addr, size, data):
        if addr == 0x364BADC:
            raise AssertionError('Unexpected model assertion')
        if addr in (0x2EE71E8, 0x2EE6EC4, 0x2907630):
            calls.append(addr)
            uc.reg_write(UC_ARM64_REG_X0, cell if addr == 0x2907630 else 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    mu.hook_add(UC_HOOK_CODE, hook)

    def run(addr, arg):
        mu.reg_write(UC_ARM64_REG_SP, 0x1000E000)
        mu.reg_write(UC_ARM64_REG_X30, stop)
        mu.reg_write(UC_ARM64_REG_X0, arg)
        mu.emu_start(addr, stop, count=2000)
        assert mu.reg_read(UC_ARM64_REG_PC) == stop
        return mu.reg_read(UC_ARM64_REG_X0)

    put(mu, cell, 13)
    for index, ei in enumerate(EI_VALUES):
        assert run(0x2E8E9D4, ei) == index, (ei, index)
    assert run(0x2E8E9D4, 0) == 13  # zero preserves the current model index
    put(mu, cell, 0xDEADBEEF)
    calls.clear()
    mu.reg_write(UC_ARM64_REG_X1, cell)
    run(0x35E7C68, 0)
    assert word(mu, cell) == 0 and not calls
    return {'numeric_ei_to_model_index': dict(zip(EI_VALUES, range(26))),
            'zero_preserves_model_index': True, 'set_exposure_index_is_noop': True}


def check_cp(raw):
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    mu.mem_map(0x108000, 0x1600000)
    mu.mem_write(0x108000, raw)
    mu.mem_map(0x2000000, 0x80000)
    bundle, snapshot, context, prepared = 0x2000000, 0x2001000, 0x2002000, 0x2004000
    put(mu, bundle, snapshot)
    put(mu, bundle + 0x3C, context)
    put(mu, snapshot + 0xB94, 7, 1)
    put(mu, context + 0x748, 0xCAFE0C80)  # LDRH must read only 3200

    # Execute the original preparation slice, after cp_GetContextBundle returns.
    for enabled, ei, old, expected in ((1, 1600, 99, 1600), (0, 400, 1600, 1600), (2, 400, 99, 99)):
        put(mu, snapshot + 0x98, enabled, ei)
        put(mu, prepared + 0x1108, old)
        mu.reg_write(UC_ARM_REG_R0, bundle)
        mu.reg_write(UC_ARM_REG_R8, prepared)
        mu.emu_start(0xA1FD49, 0xA1FDB0, count=200)
        assert mu.reg_read(UC_ARM_REG_PC) == 0xA1FDB0
        assert word(mu, prepared + 0x1108) == expected
        assert word(mu, prepared + 0x110C) == 3200

    params, stop = 0x2006000, 0x207F000
    calls, errors = [], []
    driver_rc = 0

    def hook(uc, addr, size, data):
        if addr == 0xA94A58:
            handle = word(uc, uc.reg_read(UC_ARM_REG_R2))
            calls.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1), handle))
            uc.reg_write(UC_ARM_REG_R0, driver_rc)
        elif addr == 0xA32386:
            errors.append(addr)
            uc.reg_write(UC_ARM_REG_R0, 0)
        else:
            return
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hook)

    def run(ei, base):
        put(mu, params, 3, 1, 7, 1, ei, base)
        mu.reg_write(UC_ARM_REG_R0, 0x80050001)
        mu.reg_write(UC_ARM_REG_R1, params)
        mu.reg_write(UC_ARM_REG_SP, 0x2070000)
        mu.reg_write(UC_ARM_REG_LR, stop | 1)
        mu.emu_start(0x458AD1, stop, count=3000)
        assert mu.reg_read(UC_ARM_REG_PC) == stop

    put(mu, 0x1451B0C, 2, 3, 0, 0)  # ready, same look, cached EI/base
    run(1600, 800)
    assert calls == [(1600, 800, 0x80050001)]
    run(1600, 800)
    assert len(calls) == 1  # unchanged pair suppressed
    run(0, 800)
    assert calls[-1] == (800, 800, 0x80050001)  # explicit neutralization
    run(0, 800)
    assert len(calls) == 2
    run(400, 0)
    assert len(calls) == 2 and len(errors) == 1  # zero base does NOT reset gain
    driver_rc = 1
    run(3200, 3200)
    assert word(mu, 0x1451B14) == 0 and word(mu, 0x1451B18) == 0
    driver_rc = 0
    run(3200, 3200)
    assert calls[-1] == (3200, 3200, 0x80050001) and len(calls) == 4
    return {'base_source_width_bits': 16, 'disabled_prepare_preserves_previous_ei': True,
            'zero_ei_nonzero_base_calls_unity': True, 'zero_base_logs_without_reset': True,
            'duplicate_suppressed': True, 'failed_driver_retried': True}


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=None, help='Optional JSON report output path')
    args = parser.parse_args()
    ap, cp = AP.read_bytes(), CP.read_bytes()
    result = {'status': 'PASS', 'evidence': 'offline Unicorn; external callees mocked',
              'ap_sha256': sha256(ap).hexdigest(), 'cp_sha256': sha256(cp).hexdigest(),
              'ap': check_ap(ap), 'cp': check_cp(cp)}
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
