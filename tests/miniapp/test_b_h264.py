"""Annex B Baseline H.264 fixture, restricted to one I_PCM IDR macroblock."""

import re


def ue(value):
    binary = f"{value + 1:b}"
    return "0" * (len(binary) - 1) + binary


def aligned(bits):
    if len(bits) % 8:
        raise ValueError("unaligned RBSP")
    return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))


def end_rbsp(bits):
    bits += "1"
    return aligned(bits + "0" * (-len(bits) % 8))


def nal(header, rbsp):
    ebsp = re.sub(rb"\x00\x00(?=[\x00-\x03])", b"\x00\x00\x03", rbsp)
    return b"\x00\x00\x00\x01" + bytes([header]) + ebsp


# Baseline, level 1, frame_num 4 bits, POC type 2, 1x1 progressive MB, no VUI.
SPS = bytes([66, 0xC0, 10]) + end_rbsp(
    ue(0) + ue(0) + ue(2) + ue(0) + "0" + ue(0) + ue(0) + "1100"
)
# CAVLC, one slice group, no prediction weights, default QP, no extensions.
PPS = end_rbsp(ue(0) + ue(0) + "00" + ue(0) + ue(0) + ue(0) + "000"
               + ue(0) + ue(0) + ue(0) + "000")


def access_unit(sequence):
    pixels = bytes([64 + 64 * (sequence % 2)]) * 256
    # IDR I-slice, no long-term ref, zero QP delta, I_PCM.
    bits = ue(0) + ue(7) + ue(0) + "0000" + ue(sequence % 2) + "00" + ue(0) + ue(25)
    rbsp = aligned(bits + "0" * (-len(bits) % 8)) + pixels + b"\x80" * 129
    return nal(0x67, SPS) + nal(0x68, PPS) + nal(0x65, rbsp)


class Bits:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def read(self, length):
        value = 0
        for _ in range(length):
            if self.pos >= len(self.data) * 8:
                raise ValueError("truncated slice")
            byte, bit = divmod(self.pos, 8)
            value = (value << 1) | ((self.data[byte] >> (7 - bit)) & 1)
            self.pos += 1
        return value

    def ue(self):
        zeros = 0
        while self.read(1) == 0:
            zeros += 1
            if zeros > 16:
                raise ValueError("oversized Exp-Golomb value")
        return (1 << zeros) - 1 + self.read(zeros)


class IPCMDecoder:
    """Decode only this fixed SPS/PPS and a single 8-bit 4:2:0 IDR I_PCM block."""

    def __call__(self, data):
        empty, *units = data.split(b"\x00\x00\x00\x01")
        if empty or len(units) != 3 or any(not item for item in units):
            raise ValueError("expected three Annex B NALs")
        headers = [item[0] for item in units]
        if headers != [0x67, 0x68, 0x65]:
            raise ValueError("unsupported NALs")
        sps, pps, slice_rbsp = [
            re.sub(rb"\x00\x00\x03(?=[\x00-\x03])", b"\x00\x00", item[1:])
            for item in units
        ]
        if sps != SPS or pps != PPS:
            raise ValueError("unsupported parameter sets")
        if data != nal(0x67, sps) + nal(0x68, pps) + nal(0x65, slice_rbsp):
            raise ValueError("invalid emulation prevention")
        bits = Bits(slice_rbsp)
        if ((bits.ue(), bits.ue(), bits.ue(), bits.read(4)) != (0, 7, 0, 0)
                or bits.ue() > 1 or bits.read(2) or bits.ue() or bits.ue() != 25
                or bits.read(-bits.pos % 8)):
            raise ValueError("unsupported I_PCM slice")
        start = bits.pos // 8
        if len(slice_rbsp) != start + 385 or slice_rbsp[-1] != 128:
            raise ValueError("invalid PCM payload or RBSP trailing bits")
        luma = slice_rbsp[start:start + 256]
        return [luma]
