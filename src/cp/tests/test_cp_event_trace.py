"""Offline ARM32 recorder and original RC core 2 IRQ/worker replay."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UcError, UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_THUMB
from unicorn import arm_const as arm

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tools/memdbg"))
sys.path.insert(0, str(ROOT / "tools/firmware/cp"))
from event_trace import CP_CLOCK, CP_MARKER, RING_BYTES, cp_snapshot_ring, decode_capture, measure_interval
from build_cp import run_tool

BASE = 0x108000
NATIVE = ROOT / "build/official/extracted/nflasha8/CPAPP-B.BIN"
EXPORT = ROOT / "analysis/results/cp/memdbg_cp_timing_ida.json"
SRC = ROOT / "analysis/results/cp/src_completion_contract_ida.json"
RAM = 0x3000000
STOP = RAM + 0xF000
REGS = (arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2, arm.UC_ARM_REG_R3)
IRQ_ENTER, EVENT_SET_RETURN, EVENT_WAIT_RETURN, WORKER_DISPATCH, CALLBACK = range(1, 6)
JOB_SELECTED, JOB_FINAL_STAGE = 6, 7
JOB_POOL, JOB_STRIDE, JOB_COUNT = 0x1A6D678, 0x1E8, 48
JOB_POOL_HEADER = 0x100AA4C
MARKER_OFFSET = (RING_BYTES + 63) & ~63


def put(mu, address, *words):
    mu.mem_write(address, struct.pack(f"<{len(words)}I", *words))


def get(mu, address, count=1):
    return struct.unpack(f"<{count}I", mu.mem_read(address, count * 4))


def call(mu, address, *args, until=STOP):
    mu.reg_write(arm.UC_ARM_REG_CPSR, 0x3f)
    mu.reg_write(arm.UC_ARM_REG_SP, RAM + 0xE000)
    mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
    for reg, value in zip(REGS, args):
        mu.reg_write(reg, value)
    put(mu, RAM + 0xE000, 0, 0, 0, 0)
    try:
        mu.emu_start(address | 1, until, count=50000)
    except UcError as exc:
        pc = mu.reg_read(arm.UC_ARM_REG_PC)
        cpsr = mu.reg_read(arm.UC_ARM_REG_CPSR)
        raise AssertionError(f"entry={address:#x} stopped at {pc:#x}, CPSR={cpsr:#x}") from exc
    assert mu.reg_read(arm.UC_ARM_REG_PC) == until
    return mu.reg_read(REGS[0])


def build_recorder(out, distro):
    source = Path(__file__).resolve().with_name("cp_event_trace.c")
    elf = out / "cp_event_trace.elf"
    run_tool("arm-none-eabi-gcc", [
        "-std=c11", "-Oz", "-Wall", "-Wextra", "-Werror", "-mcpu=cortex-a9", "-mthumb",
        "-ffreestanding", "-fno-builtin", "-fno-stack-protector", "-nostdlib",
        "-Wl,--build-id=none", "-Wl,-Ttext=0x10000", "-Wl,-e,cp_event_trace_init",
        "-o", elf, source,
    ], distro)
    return elf


class Recorder:
    def __init__(self, elf):
        self.mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.mu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A9)
        self.mu.mem_map(0x10000, 0x10000)
        self.mu.mem_map(RAM, 0x10000)
        with elf.open("rb") as stream:
            binary = ELFFile(stream)
            self.symbols = {sym.name: sym["st_value"] for sym in binary.get_section_by_name(".symtab").iter_symbols()}
            for section in binary.iter_sections():
                if section["sh_flags"] & 2 and section["sh_size"]:
                    self.mu.mem_write(section["sh_addr"], section.data())
        self.rings = {1: RAM, 2: RAM + 0x2000}

    def start(self, session):
        # trace pointer is r0, the aligned u64 session is r2/r3,
        # producer and post-trigger are on the stack.
        for producer, address in self.rings.items():
            self.mu.reg_write(arm.UC_ARM_REG_CPSR, 0x3f)
            self.mu.reg_write(arm.UC_ARM_REG_SP, RAM + 0xE000)
            self.mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
            for reg, value in zip(REGS, (address, 0, session, 0)):
                self.mu.reg_write(reg, value)
            put(self.mu, RAM + 0xE000, producer, 1)
            self.mu.emu_start(self.symbols["cp_event_trace_init"] | 1, STOP, count=50000)
            assert self.mu.reg_read(arm.UC_ARM_REG_PC) == STOP and self.mu.reg_read(REGS[0]) == 0

    def record(self, producer, ticks, kind, key, arg0, arg1, status=0, flags=0):
        sample = RAM + 0x4000
        self.mu.mem_write(sample, struct.pack("<QQQIIIiII", 0, ticks, key, kind, arg0, arg1, status, flags, 0))
        call(self.mu, self.symbols["cp_event_trace_record"], self.rings[producer], sample)

    def raw(self):
        return [bytes(self.mu.mem_read(address, RING_BYTES)) for address in self.rings.values()]

    def snapshot(self, producer):
        address = self.rings[producer]
        marker = bytes(self.mu.mem_read(address + MARKER_OFFSET, CP_MARKER.size))
        return marker + bytes(self.mu.mem_read(address, RING_BYTES)) + marker


def job_key(mu, address):
    slot, offset = divmod(address - JOB_POOL, JOB_STRIDE)
    if not 0 <= slot < JOB_COUNT or offset:
        return 0
    sequence = get(mu, address + 0x1D8)[0]
    return ((slot + 1) << 32) | sequence if 0 < sequence <= 0x7fffffff else 0


class NativeReplay:
    def __init__(self, raw, windows, recorder):
        self.mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.mu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A9)
        self.mu.mem_map(BASE, 0x01000000)
        self.mu.mem_write(BASE, raw)
        self.mu.mem_map(0x01108000, 0x00600000)
        self.mu.mem_map(JOB_POOL & ~0xfff, 0x7000)
        self.mu.mem_map(RAM, 0x10000)
        self.recorder = recorder
        self.windows = windows
        self.firmware_trace = False
        self.mu.hook_add(UC_HOOK_CODE, self.hook)

    def install_candidate(self, cp_dir, stock):
        manifest = json.loads((cp_dir / "manifest.json").read_text(encoding="utf-8"))
        firmware = (cp_dir / manifest["output"]).read_bytes()
        assert manifest["input_sha256"] == hashlib.sha256(stock).hexdigest()
        assert manifest["cp_sha256"] == hashlib.sha256(firmware).hexdigest()
        assert manifest["cp_event_trace"]["hooks"] == ["0xa86d32", "0xa86d7a"]
        stream, storage = (int(manifest[key], 16) for key in ("stream_va", "stream_storage"))
        self.mu.mem_write(BASE, firmware)
        self.mu.mem_write(stream, firmware[storage - BASE:storage - BASE + manifest["stream_reserved_bytes"]])
        text = int(manifest["text_va"], 16)
        self.windows = self.windows + [(text, text + manifest["text_bytes"]),
                                       (stream, stream + manifest["stream_bytes"])]
        self.firmware_trace = True
        self.identity = manifest
        self.state_addr = 0x02001000
        self.ring_addr = (self.state_addr + 44888 + 63) & ~63
        self.mu.mem_map(0x02000000, 0x20000)

    def seed_candidate(self):
        initial = self.recorder.snapshot(2)
        self.mu.mem_write(self.ring_addr, cp_snapshot_ring(initial))
        self.mu.mem_write(self.ring_addr + MARKER_OFFSET, initial[:CP_MARKER.size] + bytes(48))
        put(self.mu, 0x015643FC, self.state_addr)
        put(self.mu, self.state_addr + 0x14, 1)
        self.counter = 0x200000001

    def candidate_snapshot(self):
        marker = bytes(self.mu.mem_read(self.ring_addr + MARKER_OFFSET, CP_MARKER.size))
        return marker + bytes(self.mu.mem_read(self.ring_addr, RING_BYTES)) + marker

    def emit(self, producer, kind, key, arg0, arg1, status=0):
        self.ticks += 3
        self.recorder.record(producer, self.ticks, kind, key, arg0, arg1, status)

    def hook(self, mu, pc, size, _):
        r0, r1, r2, r3 = (mu.reg_read(reg) for reg in REGS)
        result = 0
        if pc == 0x56D4E4:
            # Model the privileged counter read only. Execute the original
            # ISB and full-width shift/return in the native clock routine.
            mu.reg_write(REGS[2], self.counter & 0xffffffff)
            mu.reg_write(REGS[3], self.counter >> 32)
            if self.firmware_trace:
                self.counter += 8
            mu.reg_write(arm.UC_ARM_REG_PC, pc + 4)
            return
        if pc == 0x4A0CF0:
            self.emit(1, IRQ_ENTER, 0, 0x11E6040, 0)
        elif pc == 0x4A0D5A:
            self.emit(1, EVENT_SET_RETURN, 1, 63, 4, self.signal_rc)
        elif pc == 0xA8B776:
            actual = get(mu, mu.reg_read(arm.UC_ARM_REG_SP))[0]
            self.emit(2, EVENT_WAIT_RETURN, self.key, 63, actual)
        elif pc == 0xA8B9F8:
            assert r0 == 0x11E6040 and self.gate
            self.emit(2, WORKER_DISPATCH, self.key, r0, 0)
        elif pc == 0xA86E2A:
            assert self.gate
            self.emit(2, CALLBACK, self.key, r1, r2, r0)
        elif pc == 0xA86D32:
            assert self.gate and r0 == self.job
            self.emit(2, JOB_SELECTED, job_key(mu, r0), r0, get(mu, r0 + 0x1D8)[0])
        elif pc == 0xA86D7A:
            assert self.gate and r0 == self.job
            self.emit(2, JOB_FINAL_STAGE, job_key(mu, r0), r0, get(mu, r0 + 0x1D8)[0],
                      self.completion_rc)

        if pc == 0x55142C:
            assert (r0, r1) == (63, 4)
            self.posts += 1
            result = self.signal_rc & 0xffffffff
            if not result:
                self.mask |= r1
        elif pc == 0x551674:
            assert r0 == 63
            self.mask &= r1
        elif pc == 0x55194C:
            assert (r0, r1, r2) == (63, 0xfffff, 1)
            self.waits += 1
            if self.waits == 1:
                # Inject the producer's latched value after the worker's
                # initialization clear, as if its wait were already armed.
                put(mu, r3, self.delivered_mask)
            else:
                assert not self.gate
                mu.reg_write(arm.UC_ARM_REG_PC, STOP | 1)
                return
        elif pc in (0xA8B648, 0xA8B688):
            assert r1 == 48 and self.gate == (pc == 0xA8B688)
            self.gate = pc == 0xA8B648
        elif pc in (0xA881D4, 0xA881C4):
            put(mu, r1, self.status[int(pc == 0xA881C4)])
        elif pc == 0xA89F82:
            result = self.completion_rc
        elif pc == 0xA8B610:
            result = 0x55
        elif pc == RAM + 0x6000:
            assert (r0, r1, r2) == (self.completion_rc, 0xCAFE, 0x55)
        elif pc not in {
            0xA87DC6, 0xA87DBE, 0xA88D7A, 0xA88DB4, 0xA88CFC, 0x56D5E8, 0xA8AE6E,
            0xA877EE, 0xA8793A, 0xA87954, 0xA892AC, 0xA89332, RAM + 0x6100, RAM + 0x6200,
        }:
            assert any(lo <= pc < hi for lo, hi in self.windows), hex(pc)
            return
        mu.reg_write(REGS[0], result)
        mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))

    def run(self, case, pairs, signal_rc=0, completion_rc=0, total_stages=1):
        mu = self.mu
        self.mask = self.delivered_mask = self.posts = self.waits = 0
        self.ticks = (1 << 32) - 5
        self.gate = False
        self.signal_rc, self.completion_rc = signal_rc, completion_rc
        if self.firmware_trace:
            self.seed_candidate()
        owner, impl, vtable = 0x11E6040, RAM + 0x3000, RAM + 0x4000
        mu.mem_write(owner, bytes(0x108))
        for address in (impl, vtable):
            mu.mem_write(address, bytes(0x200))
        mu.mem_write(JOB_POOL, bytes(JOB_COUNT * JOB_STRIDE))
        call(mu, 0xA89CA6, JOB_POOL_HEADER, JOB_POOL, JOB_COUNT)
        job = self.job = call(mu, 0xA89D22, JOB_POOL_HEADER, 2)
        other = call(mu, 0xA89D22, JOB_POOL_HEADER, 2)
        assert (job, other) == (JOB_POOL, JOB_POOL + JOB_STRIDE)
        before = job_key(mu, job)
        assert before == 0x0000000100000001
        put(mu, owner + 0x78, job, other)
        put(mu, owner + 0x90, 0xCAFE)
        put(mu, owner + 0x9C, RAM + 0x5000)
        put(mu, 0x146073C, 0)
        put(mu, 0x14607C0, 0)
        put(mu, impl, vtable)
        put(mu, vtable, RAM + 0x6101, RAM + 0x6201, 0xA89F1F)
        put(mu, job + 8, 2)
        put(mu, job + 8 + 0x13C, RAM + 0x6001)
        put(mu, job + 8 + 0x168, 0, total_stages, 0)
        put(mu, job + 0x1D0, impl)
        put(mu, job + 0x1E0, 4)
        for self.status in pairs:
            # A nonzero native event-set return reaches original BA8B after
            # the two diagnostic calls. Stop at that fault instruction.
            call(mu, 0x4A0CF0, until=0x4A0D7C if signal_rc else STOP)
        if self.mask:
            self.delivered_mask = self.mask
            self.key = 1 if self.posts == 1 else 0
            call(mu, 0xA8B722)
            assert self.waits == 2 and not self.mask
        capture = decode_capture(self.recorder.raw())
        intervals = {
            "event_set_return_to_worker": measure_interval(capture, (1, EVENT_SET_RETURN), (2, WORKER_DISPATCH)),
            "worker_to_final_callback": measure_interval(capture, (2, WORKER_DISPATCH), (2, CALLBACK)),
            "job_selected_to_final_stage": measure_interval(capture, (2, JOB_SELECTED), (2, JOB_FINAL_STAGE)),
        }
        return dict(case=case, event_posts=self.posts, wait_calls=self.waits,
                    job_key_before=before, job_key_after=job_key(mu, job), capture=capture, intervals=intervals)


def check_job_reuse(replay):
    mu = replay.mu
    mu.mem_write(JOB_POOL, bytes(JOB_COUNT * JOB_STRIDE))
    call(mu, 0xA89CA6, JOB_POOL_HEADER, JOB_POOL, JOB_COUNT)
    job = call(mu, 0xA89D22, JOB_POOL_HEADER, 2)
    assert job == JOB_POOL
    original = job_key(mu, job)
    call(mu, 0xA89D88, JOB_POOL_HEADER, job)
    retagged = job_key(mu, job)
    assert retagged == original + 1
    assert call(mu, 0xA89DA6, JOB_POOL_HEADER, job) == 0
    assert call(mu, 0xA89D22, JOB_POOL_HEADER, 2) == job
    reused = job_key(mu, job)
    assert reused == retagged + 1
    put(mu, JOB_POOL_HEADER + 8, 0x7fffffff)
    call(mu, 0xA89D88, JOB_POOL_HEADER, job)
    assert get(mu, JOB_POOL_HEADER + 8)[0] == 1
    assert job_key(mu, job) == 0x000000017fffffff
    assert job_key(mu, job + 4) == job_key(mu, JOB_POOL + JOB_COUNT * JOB_STRIDE) == 0
    return dict(address=hex(job), initial=original, retagged=retagged, reused=reused,
                native_counter_after_rollover=1)


def check_publication(recorder):
    recorder.start(41)
    mu = recorder.mu
    marker_addr = recorder.rings[1] + MARKER_OFFSET
    writes = []
    instructions = 0
    pending = None

    def on_instruction(*_):
        nonlocal instructions
        instructions += 1

    def on_marker_write(_mu, _access, address, size, value, _data):
        nonlocal pending
        assert address == marker_addr and size == 4
        writes.append(value)
        if value == 2:
            pending = recorder.snapshot(1)

    start = recorder.snapshot(1)
    hooks = [mu.hook_add(UC_HOOK_CODE, on_instruction),
             mu.hook_add(UC_HOOK_MEM_WRITE, on_marker_write, begin=marker_addr, end=marker_addr + 3)]
    mu.ctl_flush_tb()
    try:
        recorder.record(1, 7, 1, 8, 0, 0)
    finally:
        for hook in hooks:
            mu.hook_del(hook)
        mu.ctl_flush_tb()
    finished = recorder.snapshot(1)
    assert 0 < instructions < 50000 and writes == [1, 2] and pending is not None
    assert CP_MARKER.unpack_from(pending)[0] == 1
    assert cp_snapshot_ring(finished) == recorder.raw()[0]
    assert cp_snapshot_ring(start) == start[CP_MARKER.size:-CP_MARKER.size]
    stale = finished[:CP_MARKER.size] + start[CP_MARKER.size:-CP_MARKER.size] + finished[-CP_MARKER.size:]
    for sample, expected in ((pending, "in-progress"), (stale, "incomplete")):
        try:
            cp_snapshot_ring(sample)
        except ValueError as exc:
            assert expected in str(exc)
        else:
            raise AssertionError(f"Snapshot accepted: {expected}")
    return dict(publication_writes=writes, rejected_pending=True, rejected_old_payload=True,
                recorder_instructions=instructions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cp-dir", type=Path, help="Also replay the linked optional CP trace candidate")
    parser.add_argument("--wsl-distro", default="Ubuntu-26.04")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    raw = NATIVE.read_bytes()
    evidence = json.loads(EXPORT.read_text(encoding="utf-8"))
    source = json.loads(SRC.read_text(encoding="utf-8"))
    assert hashlib.sha256(raw).hexdigest() == evidence["official_cp_sha256"] == source["source_sha256"]
    byte_regions = evidence["windows"] + [chunk for item in source["functions"] for chunk in item["chunks"]]
    ranges = []
    for item in byte_regions:
        va = int(item["va"], 16)
        binary = bytes.fromhex(item["bytes_hex"])
        assert binary == raw[va - BASE:va - BASE + len(binary)]
        ranges.append((va, va + len(binary)))

    recorder = Recorder(build_recorder(args.out, args.wsl_distro))
    replay = NativeReplay(raw, ranges, recorder)
    candidate = NativeReplay(raw, ranges, recorder) if args.cp_dir else None
    if candidate:
        candidate.install_candidate(args.cp_dir, raw)
    for counter in (0, 1, 2, 0x1FFFFFFFF, 0x200000000, 0xFFFFFFFFFFFFFFFF):
        replay.counter = counter
        low = call(replay.mu, 0xACDFEE)
        assert (low | replay.mu.reg_read(REGS[1]) << 32) == counter >> 1

    scenarios = (
        ("partial", [(1, 0)], 0, 0, 1, 0, 0),
        ("paired", [(1, 0), (0, 1)], 0, 0, 1, 1, 1),
        ("paired_final_error", [(1, 1)], 0, 8, 1, 1, 1),
        ("paired_intermediate_stage", [(1, 1)], 0, 0, 2, 1, 0),
        ("signal_error", [(1, 1)], -5, 0, 1, 1, 0),
        ("coalesced", [(1, 1), (1, 1)], 0, 0, 1, 2, 1),
    )
    cases = []
    for session, (name, pairs, signal, completion, stages, posts, callbacks) in enumerate(scenarios, 1):
        recorder.start(session)
        row = replay.run(name, pairs, signal, completion, stages)
        rows = row["capture"]["events"]
        assert row["event_posts"] == posts
        assert sum(e["kind"] == CALLBACK for e in rows) == callbacks
        assert all(e["status"] == completion for e in rows if e["kind"] == CALLBACK)
        job_interval = row["intervals"]["job_selected_to_final_stage"]
        assert len(job_interval["matched"]) == callbacks
        if callbacks:
            assert job_interval["matched"][0]["correlation"] == row["job_key_before"]
            assert row["job_key_after"] != row["job_key_before"]
        else:
            assert row["job_key_after"] == row["job_key_before"]
        handoff = row["intervals"]["event_set_return_to_worker"]
        assert len(handoff["matched"]) == int(posts == 1 and not signal)
        if name == "coalesced":
            assert handoff["unresolved"][0]["reason"] == "duplicate_endpoint" and len(handoff["unkeyed"]) == 1
        if name == "signal_error":
            assert handoff["unresolved"][0]["reason"] == "missing_end"
        if name == "paired_intermediate_stage":
            assert row["intervals"]["worker_to_final_callback"]["unresolved"][0]["reason"] == "missing_end"
        assert row["capture"]["clock"] == CP_CLOCK
        assert all(not r["invalid_slots"] and not r["missing_in_window"] for r in row["capture"]["rings"])
        for producer, ring in enumerate(recorder.raw(), 1):
            (args.out / f"{name}-{producer}.bin").write_bytes(ring)
            snapshot = recorder.snapshot(producer)
            assert cp_snapshot_ring(snapshot) == ring
            (args.out / f"{name}-{producer}.snapshot").write_bytes(snapshot)
        if candidate:
            recorder.start(session)
            patched = candidate.run(name, pairs, signal, completion, stages)
            assert patched["job_key_after"] == row["job_key_after"]
            assert patched["event_posts"] == row["event_posts"] and patched["wait_calls"] == row["wait_calls"]
            snapshot = candidate.candidate_snapshot()
            actual = decode_capture([cp_snapshot_ring(snapshot)])
            expected = [e for e in rows if e["kind"] in (JOB_SELECTED, JOB_FINAL_STAGE)]
            fields = ("kind", "correlation", "arg0", "arg1", "status")
            assert [tuple(e[k] for k in fields) for e in actual["events"]] == [
                tuple(e[k] for k in fields) for e in expected]
            assert bool(actual["rings"][0]["trigger_sequence"]) == bool(completion and callbacks)
            if len(expected) == 2:
                span = measure_interval(actual, (2, JOB_SELECTED), (2, JOB_FINAL_STAGE))
                assert span["matched"][0]["elapsed_ticks"] == 4
            (args.out / f"{name}-linked.snapshot").write_bytes(snapshot)
            row["linked_cp_events"] = actual["events"]
        cases.append(row)

    recorder.start(40)
    for i in range(1, 142):
        recorder.record(1, i, 90, i, 0, 0, flags=int(i == 139 or i == 140))
    capture = decode_capture(recorder.raw())
    ring = capture["rings"][0]
    assert ring["newest_sequence"] == 140 and ring["overwritten"] == 12
    assert ring["frozen"] and ring["trigger_sequence"] == 139
    assert not ring["invalid_slots"] and not ring["missing_in_window"]
    reuse = check_job_reuse(replay)
    publication = check_publication(recorder)
    (args.out / "review.json").write_text(json.dumps(dict(
        clock_cases=6, cases=cases, wrap_and_freeze=ring,
        job_reuse=reuse,
        publication=publication,
        linked_cp_sha256=candidate.identity["cp_sha256"] if candidate else None,
        hardware_tested=False, clock_source="original shift with injected 64-bit CNT sample",
        case_ticks="synthetic increments", official_cp_sha256=evidence["official_cp_sha256"],
    ), indent=2) + "\n", encoding="utf-8")
    print("CP trace: clock, IRQ/worker, job reuse, marker snapshots and ring wrap/freeze passed")


if __name__ == "__main__":
    main()
