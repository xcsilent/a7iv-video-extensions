#!/usr/bin/env python3
"""Offline unit tests & official 6.02 roundtrip verification for af_abi.h and pack_afm.py."""
from __future__ import annotations

import json
from pathlib import Path
import re
import struct
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.af_plugin.pack_afm import (  # noqa: E402
    AED2_DIC_STRIDE,
    AED2_S2_DIC2_OFF,
    AED2_TABLES_OFF,
    AF_EXT_HDR_SIZE,
    AF_EXT_MAGIC_U32,
    AF_EXT_MAX_PAYLOAD,
    AF_I18N_ENTRY_SIZE,
    AF_I18N_HDR_SIZE,
    AF_I18N_MAGIC_U32,
    AF_ICON_CHUNK_SIZE,
    AF_ICON_H,
    AF_ICON_MAGIC_U32,
    AF_ICON_PIXEL_BYTES,
    AF_ICON_W,
    AF_LANG_COUNT,
    AF_TLV_METRICS,
    AF_TLV_NOTE,
    AFM_AUTHOR_BYTES,
    AFM_BADGE_BYTES,
    AFM_DESC_BYTES,
    AFM_FLAG_HAS_EXT,
    AFM_FLAG_HAS_I18N,
    AFM_FLAG_HAS_ICON,
    AFM_FLAG_PREFER_STOCK_ICON,
    AFM_HEADER_SIZE,
    AFM_HW_PROFILE_A7IV,
    AFM_MAGIC_U32,
    AFM_MAX_FILE_SIZE,
    AFM_MAX_SECTIONS,
    AFM_NAME_BYTES,
    AFM_VERSION,
    BED_S1_CLAMPS_OFF,
    BED_S1_SHIFTS_OFF,
    BED_S2_DIC2_OFF,
    BED_STAGE2_BIAS_PAD_RANGES,
    BED_STAGE2_IDK_START,
    BED_STAGE2_PAD4_RANGES,
    BED_STAGE2_TAIL_START,
    DEFAULT_OFFICIAL_SABIN_DIR,
    OFFICIAL_LANGUAGES,
    PDN_BIAS_PAD_RANGES,
    PDN_META_START,
    PDN_PAD8_RANGES,
    SLOT_AED2,
    SLOT_BED,
    SLOT_HUMAN_PDN,
    SLOT_HUMAN_TRIO,
    TARGET_AED2_DIC1,
    TARGET_AED2_DIC2,
    TARGET_AED2_DICA_S2F,
    TARGET_AED2_DICB_S2F,
    TARGET_BED_DIC1,
    TARGET_BED_DIC2,
    TARGET_COUNT,
    TARGET_FDN_FRONT,
    TARGET_FDN_SIDE,
    TARGET_INFO,
    TARGET_PDN_DIC,
    AfmError,
    AfmI18nEntry,
    AfmTlv,
    compute_header_crc32,
    encode_afmi_chunk,
    main as pack_afm_main,
    pack_afm,
    parse_lang_id,
    unpack_and_verify_afm,
    validate_sd_filename,
)

AF_ABI_H = REPO_ROOT / "tools/firmware/abi/af_abi.h"


class TestAfAbiConsistency(unittest.TestCase):
    """Ensure tools/firmware/abi/af_abi.h constants stay in 1:1 sync with pack_afm.py."""

    def test_header_defines_match_python(self) -> None:
        text = AF_ABI_H.read_text(encoding="utf-8")

        def get_u32(name: str) -> int:
            m = re.search(rf"^#define\s+{re.escape(name)}\s+(0x[0-9A-Fa-f]+|\d+)u?\b", text, re.MULTILINE)
            self.assertIsNotNone(m, f"Missing #define {name} in {AF_ABI_H}")
            return int(m.group(1), 0)

        self.assertEqual(get_u32("A7IV_AFM_MAGIC"), AFM_MAGIC_U32)
        self.assertEqual(get_u32("A7IV_AFM_VERSION"), AFM_VERSION)
        self.assertEqual(get_u32("A7IV_AFM_HW_PROFILE_A7IV"), AFM_HW_PROFILE_A7IV)
        self.assertEqual(get_u32("A7IV_AFM_HEADER_SIZE"), AFM_HEADER_SIZE)
        self.assertEqual(get_u32("A7IV_AFM_BADGE_BYTES"), AFM_BADGE_BYTES)
        self.assertEqual(get_u32("A7IV_AFM_NAME_BYTES"), AFM_NAME_BYTES)
        self.assertEqual(get_u32("A7IV_AFM_DESC_BYTES"), AFM_DESC_BYTES)
        self.assertEqual(get_u32("A7IV_AFM_AUTHOR_BYTES"), AFM_AUTHOR_BYTES)
        self.assertEqual(get_u32("A7IV_AFM_MAX_SECTIONS"), AFM_MAX_SECTIONS)
        self.assertEqual(get_u32("A7IV_AFM_MAX_FILE_SIZE"), AFM_MAX_FILE_SIZE)
        self.assertEqual(get_u32("A7IV_AFM_SLOT_BED"), SLOT_BED)
        self.assertEqual(get_u32("A7IV_AFM_SLOT_HUMAN_PDN"), SLOT_HUMAN_PDN)
        self.assertEqual(get_u32("A7IV_AFM_SLOT_HUMAN_TRIO"), SLOT_HUMAN_TRIO)
        self.assertEqual(get_u32("A7IV_AFM_SLOT_AED2"), SLOT_AED2)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_COUNT"), TARGET_COUNT)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_BED_DIC1"), TARGET_BED_DIC1)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_BED_DIC2"), TARGET_BED_DIC2)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_PDN_DIC"), TARGET_PDN_DIC)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_FDN_FRONT"), TARGET_FDN_FRONT)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_FDN_SIDE"), TARGET_FDN_SIDE)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_AED2_DIC1"), TARGET_AED2_DIC1)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_AED2_DIC2"), TARGET_AED2_DIC2)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_AED2_DICA_S2F"), TARGET_AED2_DICA_S2F)
        self.assertEqual(get_u32("A7IV_AFM_TARGET_AED2_DICB_S2F"), TARGET_AED2_DICB_S2F)
        for name, tid in (
            ("A7IV_AFM_SIZE_BED_DIC1", TARGET_BED_DIC1),
            ("A7IV_AFM_SIZE_BED_DIC2", TARGET_BED_DIC2),
            ("A7IV_AFM_SIZE_PDN_DIC", TARGET_PDN_DIC),
            ("A7IV_AFM_SIZE_FDN_FRONT", TARGET_FDN_FRONT),
            ("A7IV_AFM_SIZE_FDN_SIDE", TARGET_FDN_SIDE),
            ("A7IV_AFM_SIZE_AED2_DIC1", TARGET_AED2_DIC1),
            ("A7IV_AFM_SIZE_AED2_DIC2", TARGET_AED2_DIC2),
            ("A7IV_AFM_SIZE_AED2_DICA_S2F", TARGET_AED2_DICA_S2F),
            ("A7IV_AFM_SIZE_AED2_DICB_S2F", TARGET_AED2_DICB_S2F),
        ):
            self.assertEqual(get_u32(name), TARGET_INFO[tid][1])
        self.assertEqual(get_u32("A7IV_AF_ICON_MAGIC"), AF_ICON_MAGIC_U32)
        self.assertEqual(get_u32("A7IV_AF_ICON_W"), AF_ICON_W)
        self.assertEqual(get_u32("A7IV_AF_ICON_H"), AF_ICON_H)
        self.assertEqual(get_u32("A7IV_AF_ICON_CHUNK_SIZE"), AF_ICON_CHUNK_SIZE)
        self.assertEqual(get_u32("A7IV_AF_LANG_COUNT"), AF_LANG_COUNT)
        self.assertEqual(get_u32("A7IV_AF_I18N_MAGIC"), AF_I18N_MAGIC_U32)
        self.assertEqual(get_u32("A7IV_AF_I18N_HDR_SIZE"), AF_I18N_HDR_SIZE)
        self.assertEqual(get_u32("A7IV_AF_I18N_ENTRY_SIZE"), AF_I18N_ENTRY_SIZE)
        self.assertEqual(get_u32("A7IV_AF_EXT_MAGIC"), AF_EXT_MAGIC_U32)
        self.assertEqual(get_u32("A7IV_AF_EXT_HDR_SIZE"), AF_EXT_HDR_SIZE)
        self.assertEqual(get_u32("A7IV_AF_EXT_MAX_PAYLOAD"), AF_EXT_MAX_PAYLOAD)
        self.assertEqual(get_u32("A7IV_AF_STOCK_SUBJ_RAW_PAGE"), 537)
        self.assertEqual(get_u32("A7IV_AF_STOCK_SUBJ_UI_ID"), 525)
        self.assertEqual(get_u32("A7IV_AF_STOCK_SUBJ_CAT_ID"), 1504)
        self.assertEqual(get_u32("A7IV_AF_STOCK_SUBJ_GRP_ID"), 25)
        self.assertEqual(get_u32("A7IV_AF_STOCK_SUBJ_ANIMAL_R_VA"), 0x01C60A5C)
        self.assertIn('"_ZN2ux6gfxeng10TextSprite9setStringEj"', text)


class TestAfmContainerAndInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sabin = DEFAULT_OFFICIAL_SABIN_DIR
        if not (cls.sabin / "bed_dic1.bin").is_file():
            raise unittest.SkipTest(f"Official sabin directory missing: {cls.sabin}")
        cls.bed1 = (cls.sabin / "bed_dic1.bin").read_bytes()
        cls.bed2 = (cls.sabin / "bed_dic2.bin").read_bytes()
        cls.aed1 = (cls.sabin / "aed2_dic1.bin").read_bytes()
        cls.aed2 = (cls.sabin / "aed2_dic2.bin").read_bytes()
        cls.s2fa = (cls.sabin / "aed2_dica_s2f.bin").read_bytes()
        cls.s2fb = (cls.sabin / "aed2_dicb_s2f.bin").read_bytes()
        cls.pdn = (cls.sabin / "pdn_dic.bin").read_bytes()
        cls.fdn_f = (cls.sabin / "fdn_front_dict.bin").read_bytes()
        cls.fdn_s = (cls.sabin / "fdn_side_dict.bin").read_bytes()

    def test_stock_roundtrip_all_four_slots(self) -> None:
        bed_afm = pack_afm(
            SLOT_BED,
            "Car 2026",
            {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: self.bed2},
            default_desc="Detects vehicles.",
            badge="CAR",
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        self.assertEqual(len(bed_afm), AFM_HEADER_SIZE + len(self.bed1) + len(self.bed2))
        pkg_bed = unpack_and_verify_afm(bed_afm, official_sabin_dir=self.sabin, check_invariants=True)
        self.assertEqual(pkg_bed.default_name, "Car 2026")
        self.assertEqual(pkg_bed.default_desc, "Detects vehicles.")
        self.assertEqual(pkg_bed.badge, "CAR")
        self.assertEqual(pkg_bed.sections[0].payload, self.bed1)
        self.assertEqual(pkg_bed.sections[1].payload, self.bed2)

        aed_afm = pack_afm(
            SLOT_AED2,
            "Car AED2",
            {
                TARGET_AED2_DIC1: self.aed1,
                TARGET_AED2_DIC2: self.aed2,
                TARGET_AED2_DICA_S2F: self.s2fa,
                TARGET_AED2_DICB_S2F: self.s2fb,
            },
            badge="CAR",
            subject_class=1,
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        self.assertEqual(
            len(aed_afm),
            AFM_HEADER_SIZE + len(self.aed1) + len(self.aed2) + len(self.s2fa) + len(self.s2fb),
        )
        pkg_aed = unpack_and_verify_afm(aed_afm, official_sabin_dir=self.sabin, check_invariants=True)
        self.assertEqual(pkg_aed.host_slot, SLOT_AED2)
        self.assertEqual(len(pkg_aed.sections), 4)
        self.assertEqual(pkg_aed.sections[2].payload, self.s2fa)
        self.assertEqual(pkg_aed.sections[3].payload, self.s2fb)

        pdn_afm = pack_afm(
            SLOT_HUMAN_PDN,
            "Eye PDN",
            {TARGET_PDN_DIC: self.pdn},
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        pkg_pdn = unpack_and_verify_afm(pdn_afm, official_sabin_dir=self.sabin, check_invariants=True)
        self.assertEqual(len(pkg_pdn.sections), 1)
        self.assertEqual(pkg_pdn.sections[0].payload, self.pdn)

        trio_afm = pack_afm(
            SLOT_HUMAN_TRIO,
            "Human Trio",
            {
                TARGET_FDN_FRONT: self.fdn_f,
                TARGET_FDN_SIDE: self.fdn_s,
                TARGET_PDN_DIC: self.pdn,
            },
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        pkg_trio = unpack_and_verify_afm(trio_afm, official_sabin_dir=self.sabin, check_invariants=True)
        self.assertEqual(len(pkg_trio.sections), 3)

    def test_optional_afmi_afml_34langs_and_afmx_roundtrip(self) -> None:
        icon = encode_afmi_chunk(bytes([(i * 17) & 0xFF for i in range(AF_ICON_PIXEL_BYTES)]))
        all_34 = [
            AfmI18nEntry(lang_id=lid, name=f"Car-{code}", desc=f"Detects cars ({native})")
            for lid, code, native in OFFICIAL_LANGUAGES
        ]
        self.assertEqual(len(all_34), 34)
        self.assertEqual(parse_lang_id("zh-CN"), 25)
        self.assertEqual(parse_lang_id("zh-TW"), 24)
        self.assertEqual(parse_lang_id("pt-BR"), 32)
        self.assertEqual(parse_lang_id("fr-CA"), 33)

        tlvs = [
            AfmTlv(AF_TLV_NOTE, b"COCO2017 car+truck dual-dict"),
            AfmTlv(AF_TLV_METRICS, b"dicA_auc=0.9411;dicB_auc=0.9380"),
        ]
        blob = pack_afm(
            SLOT_AED2,
            "Car",
            {
                TARGET_AED2_DIC1: self.aed1,
                TARGET_AED2_DIC2: self.aed2,
                TARGET_AED2_DICA_S2F: self.s2fa,
                TARGET_AED2_DICB_S2F: self.s2fb,
            },
            default_desc="Detects cars and vehicles.",
            badge="CAR",
            author="SilentX",
            model_ver=0x0102,
            subject_class=1,
            prefer_stock_icon=True,
            icon_chunk=icon,
            i18n_entries=all_34,
            ext_tlvs=tlvs,
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        pkg = unpack_and_verify_afm(blob, official_sabin_dir=self.sabin, check_invariants=True)
        self.assertEqual(
            pkg.flags,
            AFM_FLAG_HAS_ICON | AFM_FLAG_HAS_I18N | AFM_FLAG_HAS_EXT | AFM_FLAG_PREFER_STOCK_ICON,
        )
        self.assertEqual(pkg.author, "SilentX")
        self.assertEqual(pkg.model_ver, 0x0102)
        self.assertEqual(pkg.icon_chunk, icon)
        self.assertEqual(len(pkg.i18n_entries), 34)
        self.assertEqual(pkg.i18n_entries[25].name, "Car-zh-CN")
        self.assertEqual(len(pkg.ext_tlvs), 2)
        self.assertEqual(pkg.ext_tlvs[0].value, b"COCO2017 car+truck dual-dict")

        # Corrupt a byte inside AFMI -> rejected
        icon_off = struct.unpack_from("<I", blob, 0xC0)[0]
        bad_ic = bytearray(blob)
        bad_ic[icon_off + 100] ^= 0xFF
        with self.assertRaisesRegex(AfmError, "AFMI"):
            unpack_and_verify_afm(bytes(bad_ic))

        # Corrupt a byte inside AFML -> rejected
        i18n_off = struct.unpack_from("<I", blob, 0xCC)[0]
        bad_ml = bytearray(blob)
        bad_ml[i18n_off + 32] ^= 0x01
        with self.assertRaisesRegex(AfmError, "AFML"):
            unpack_and_verify_afm(bytes(bad_ml))

        # Corrupt a byte inside AFMX -> rejected
        ext_off = struct.unpack_from("<I", blob, 0xE8)[0]
        bad_mx = bytearray(blob)
        bad_mx[ext_off + 20] ^= 0x01
        with self.assertRaisesRegex(AfmError, "AFMX"):
            unpack_and_verify_afm(bytes(bad_mx))

    def test_header_and_payload_corruption_rejected(self) -> None:
        blob = pack_afm(
            SLOT_BED,
            "Car",
            {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: self.bed2},
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        # Flip 1 byte in header -> header CRC mismatch
        bad_hdr = bytearray(blob)
        bad_hdr[0x20] ^= 0x01
        with self.assertRaisesRegex(AfmError, "Header CRC-32 mismatch"):
            unpack_and_verify_afm(bytes(bad_hdr))

        # Flip 1 byte in payload -> section CRC mismatch
        bad_pay = bytearray(blob)
        bad_pay[AFM_HEADER_SIZE + 1234] ^= 0x80
        with self.assertRaisesRegex(AfmError, "CRC-32 mismatch"):
            unpack_and_verify_afm(bytes(bad_pay))

        # Recompute header CRC with non-zero reserved tail -> rejected
        bad_res = bytearray(blob)
        bad_res[0xF4] = 0xAA
        new_crc = compute_header_crc32(bad_res[:AFM_HEADER_SIZE])
        struct.pack_into("<I", bad_res, 0x10, new_crc)
        with self.assertRaisesRegex(AfmError, "reserved"):
            unpack_and_verify_afm(bytes(bad_res))

        # Trailing garbage byte -> total_size mismatch
        with self.assertRaisesRegex(AfmError, "total_size mismatch"):
            unpack_and_verify_afm(blob + b"\x00")

    def test_bed_hardware_invariants_enforced(self) -> None:
        # 1. Stage-1 clamp mutation
        bad_d2 = bytearray(self.bed2)
        bad_d2[BED_S1_CLAMPS_OFF - len(self.bed1)] ^= 0x01
        with self.assertRaisesRegex(AfmError, "Stage-1 clamps"):
            pack_afm(SLOT_BED, "Bad", {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: bytes(bad_d2)}, official_sabin_dir=self.sabin)

        # 2. Stage-1 shift mutation
        bad_d2 = bytearray(self.bed2)
        bad_d2[BED_S1_SHIFTS_OFF - len(self.bed1)] ^= 0x01
        with self.assertRaisesRegex(AfmError, "Stage-1 shifts"):
            pack_afm(SLOT_BED, "Bad", {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: bytes(bad_d2)}, official_sabin_dir=self.sabin)

        # 3. Stage-1 PAD4 non-zero violation
        bad_d1 = bytearray(self.bed1)
        bad_d1[0x49448 + 6] = 0x01
        with self.assertRaisesRegex(AfmError, "non-zero alignment padding"):
            pack_afm(SLOT_BED, "Bad", {TARGET_BED_DIC1: bytes(bad_d1), TARGET_BED_DIC2: self.bed2}, official_sabin_dir=self.sabin)

        # 4. Stage-2 ID_k mutation
        bad_d2 = bytearray(self.bed2)
        bad_d2[BED_STAGE2_IDK_START] ^= 0x01
        with self.assertRaisesRegex(AfmError, "ID_k"):
            pack_afm(SLOT_BED, "Bad", {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: bytes(bad_d2)}, official_sabin_dir=self.sabin)

        # 5. Stage-2 clamps/shifts tail mutation
        bad_d2 = bytearray(self.bed2)
        bad_d2[BED_STAGE2_TAIL_START + 4] ^= 0x01
        with self.assertRaisesRegex(AfmError, "Stage-2 clamps/shifts"):
            pack_afm(SLOT_BED, "Bad", {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: bytes(bad_d2)}, official_sabin_dir=self.sabin)

        # 6. Stage-2 PAD4 non-zero violation
        bad_d2 = bytearray(self.bed2)
        bad_d2[BED_S2_DIC2_OFF + BED_STAGE2_PAD4_RANGES[0][1] + 6] = 0x01
        with self.assertRaisesRegex(AfmError, "Stage-2 L3_w: non-zero alignment padding"):
            pack_afm(SLOT_BED, "Bad", {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: bytes(bad_d2)}, official_sabin_dir=self.sabin)

        # 7. Stage-2 bias alignment zero-padding violation
        for name, rel_start, _rel_end, _stride_i16, active_i16 in BED_STAGE2_BIAS_PAD_RANGES:
            bad_d2 = bytearray(self.bed2)
            bad_d2[BED_S2_DIC2_OFF + rel_start + active_i16 * 2] = 0x01
            with self.assertRaisesRegex(AfmError, f"Stage-2 {name}: non-zero alignment padding"):
                pack_afm(SLOT_BED, "Bad", {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: bytes(bad_d2)}, official_sabin_dir=self.sabin)

    def test_aed2_hardware_invariants_enforced(self) -> None:
        # 1. dicB copying dicA's Q12 T2/T3/T4 tables MUST be allowed
        full = bytearray(self.aed1 + self.aed2)
        full[AED2_DIC_STRIDE + AED2_TABLES_OFF : 2 * AED2_DIC_STRIDE] = full[AED2_TABLES_OFF:AED2_DIC_STRIDE]
        blob = pack_afm(
            SLOT_AED2,
            "Car Q12",
            {
                TARGET_AED2_DIC1: bytes(full[: len(self.aed1)]),
                TARGET_AED2_DIC2: bytes(full[len(self.aed1) :]),
                TARGET_AED2_DICA_S2F: self.s2fa,
                TARGET_AED2_DICB_S2F: self.s2fb,
            },
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        self.assertGreater(len(blob), 1_000_000)

        # 2. Mutating dicA table -> rejected
        bad_full = bytearray(self.aed1 + self.aed2)
        bad_full[AED2_TABLES_OFF] ^= 0x01
        with self.assertRaisesRegex(AfmError, "dicA T2/T3/T4"):
            pack_afm(
                SLOT_AED2,
                "Bad",
                {
                    TARGET_AED2_DIC1: bytes(bad_full[: len(self.aed1)]),
                    TARGET_AED2_DIC2: bytes(bad_full[len(self.aed1) :]),
                    TARGET_AED2_DICA_S2F: self.s2fa,
                    TARGET_AED2_DICB_S2F: self.s2fb,
                },
                official_sabin_dir=self.sabin,
            )

        # 3. Stage-2 OV9 ID_k mutation -> rejected
        bad_d2 = bytearray(self.aed2)
        bad_d2[AED2_S2_DIC2_OFF + 0x0BF68] ^= 0x01
        with self.assertRaisesRegex(AfmError, "AED2 Stage-2 fixed identity kernel"):
            pack_afm(
                SLOT_AED2,
                "Bad",
                {
                    TARGET_AED2_DIC1: self.aed1,
                    TARGET_AED2_DIC2: bytes(bad_d2),
                    TARGET_AED2_DICA_S2F: self.s2fa,
                    TARGET_AED2_DICB_S2F: self.s2fb,
                },
                official_sabin_dir=self.sabin,
            )

        # 4. Corrupt S2F LUT value > 1.0 -> rejected
        bad_s2f = bytearray(self.s2fa)
        struct.pack_into("<f", bad_s2f, 64, 1.5)
        with self.assertRaisesRegex(AfmError, "LUT\\[0\\] out of"):
            pack_afm(
                SLOT_AED2,
                "Bad",
                {
                    TARGET_AED2_DIC1: self.aed1,
                    TARGET_AED2_DIC2: self.aed2,
                    TARGET_AED2_DICA_S2F: bytes(bad_s2f),
                    TARGET_AED2_DICB_S2F: self.s2fb,
                },
                official_sabin_dir=self.sabin,
            )

    def test_pdn_and_fdn_hardware_invariants_enforced(self) -> None:
        bad_pdn = bytearray(self.pdn)
        bad_pdn[PDN_META_START] ^= 0x01
        with self.assertRaisesRegex(AfmError, "PDN Q_shifts"):
            pack_afm(SLOT_HUMAN_PDN, "Bad", {TARGET_PDN_DIC: bytes(bad_pdn)}, official_sabin_dir=self.sabin)

        bad_pdn = bytearray(self.pdn)
        bad_pdn[PDN_PAD8_RANGES[0][1] + 10] = 0x01
        with self.assertRaisesRegex(AfmError, "PDN L9_w: non-zero alignment padding"):
            pack_afm(SLOT_HUMAN_PDN, "Bad", {TARGET_PDN_DIC: bytes(bad_pdn)}, official_sabin_dir=self.sabin)

        for name, start, _end, _stride_i16, active_i16 in PDN_BIAS_PAD_RANGES:
            bad_pdn = bytearray(self.pdn)
            bad_pdn[start + active_i16 * 2] = 0x01
            with self.assertRaisesRegex(AfmError, f"PDN {name}: non-zero alignment padding"):
                pack_afm(SLOT_HUMAN_PDN, "Bad", {TARGET_PDN_DIC: bytes(bad_pdn)}, official_sabin_dir=self.sabin)

        bad_fdn = bytearray(self.fdn_f)
        bad_fdn[0] ^= 0x01
        with self.assertRaisesRegex(AfmError, "fdn_front_dict.bin"):
            pack_afm(
                SLOT_HUMAN_TRIO,
                "Bad",
                {TARGET_FDN_FRONT: bytes(bad_fdn), TARGET_FDN_SIDE: self.fdn_s, TARGET_PDN_DIC: self.pdn},
                official_sabin_dir=self.sabin,
            )

    def test_sd_filename_ascii_gate(self) -> None:
        validate_sd_filename(Path("car_2026.afm"))
        validate_sd_filename(Path("CAR-01.AFM"))
        for bad in ("汽车.afm", "..car.afm", "a..b.afm", ".hidden.afm", "car 1.afm", "car.bin"):
            with self.assertRaises(AfmError):
                validate_sd_filename(Path(bad))

    def test_utf8_display_name_truncation_preserves_nul(self) -> None:
        long_zh = "汽车追焦自定义超长模型名称测试一二三四"
        blob = pack_afm(
            SLOT_BED,
            long_zh,
            {TARGET_BED_DIC1: self.bed1, TARGET_BED_DIC2: self.bed2},
            official_sabin_dir=self.sabin,
            check_invariants=True,
        )
        pkg = unpack_and_verify_afm(blob)
        self.assertLessEqual(len(pkg.default_name.encode("utf-8")), AFM_NAME_BYTES - 1)
        self.assertTrue(long_zh.startswith(pkg.default_name))

    def test_cli_pack_verify_unpack_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            out_afm = td_p / "stock_aed2.afm"
            out_json = td_p / "stock_aed2.json"
            unp_dir = td_p / "unpacked"
            rc = pack_afm_main([
                "pack",
                "--slot", "aed2",
                "--name", "Car",
                "--desc", "Detects cars.",
                "--badge", "CAR",
                "--name-sc", "汽车",
                "--desc-sc", "检测汽车与车辆目标。",
                "--aed2-dic1", str(self.sabin / "aed2_dic1.bin"),
                "--aed2-dic2", str(self.sabin / "aed2_dic2.bin"),
                "--aed2-dica-s2f", str(self.sabin / "aed2_dica_s2f.bin"),
                "--aed2-dicb-s2f", str(self.sabin / "aed2_dicb_s2f.bin"),
                "--out", str(out_afm),
                "--manifest", str(out_json),
            ])
            self.assertEqual(rc, 0)
            self.assertTrue(out_afm.is_file())
            mf = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(mf["host_slot"], "aed2")
            self.assertEqual(mf["badge"], "CAR")
            self.assertEqual(len(mf["i18n"]), 1)
            self.assertEqual(mf["i18n"][0]["lang_id"], 25)
            self.assertEqual(pack_afm_main(["verify", str(out_afm), "--check-invariants", "--strict-filename"]), 0)
            self.assertEqual(pack_afm_main(["unpack", str(out_afm), "--out-dir", str(unp_dir)]), 0)
            self.assertEqual((unp_dir / "aed2_dic1.bin").read_bytes(), self.aed1)
            self.assertEqual((unp_dir / "aed2_dic2.bin").read_bytes(), self.aed2)
            self.assertEqual((unp_dir / "aed2_dica_s2f.bin").read_bytes(), self.s2fa)
            self.assertEqual((unp_dir / "aed2_dicb_s2f.bin").read_bytes(), self.s2fb)


if __name__ == "__main__":
    unittest.main(verbosity=2)
