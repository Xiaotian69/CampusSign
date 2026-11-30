"""AES-128-ECB 解密（U校园答案串用）。

服务端把答案加密成 `unipus.<hex>`，密钥是固定前缀 "1a2b3c4d" + 响应里的 `k`，
ECB、16 字节分组、尾部补 0（不是 PKCS7）。

优先用 pycryptodome / pycryptodomex；都没装时用下面这份纯 Python 实现兜底，
保证"只装了 playwright 也能答题"。纯 Python 版本在 tests/test_aes.py 里和
pycryptodome 做过逐块比对。
"""

from __future__ import annotations

SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d8311504c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d197360814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df8ca1890dbfe6426841992d0fb054bb16"
)

INV_SBOX = bytearray(256)
for _i, _v in enumerate(SBOX):
    INV_SBOX[_v] = _i
INV_SBOX = bytes(INV_SBOX)

RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a = (a ^ 0x1B) & 0xFF
    return a & 0xFF


def _mul(a: int, b: int) -> int:
    result = 0
    for _ in range(8):
        if b & 1:
            result ^= a
        a = _xtime(a)
        b >>= 1
    return result & 0xFF


def _expand_key(key: bytes) -> list[list[int]]:
    if len(key) != 16:
        raise ValueError("AES-128 需要 16 字节密钥")
    words = [list(key[i * 4 : i * 4 + 4]) for i in range(4)]
    for i in range(4, 44):
        temp = list(words[i - 1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [SBOX[b] for b in temp]
            temp[0] ^= RCON[i // 4 - 1]
        words.append([words[i - 4][j] ^ temp[j] for j in range(4)])
    return [sum(words[r * 4 : r * 4 + 4], []) for r in range(11)]


def _decrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    state = [block[i] ^ round_keys[10][i] for i in range(16)]
    for rnd in range(9, 0, -1):
        # InvShiftRows（state 按列优先存放）
        state = [
            state[0], state[13], state[10], state[7],
            state[4], state[1], state[14], state[11],
            state[8], state[5], state[2], state[15],
            state[12], state[9], state[6], state[3],
        ]
        state = [INV_SBOX[b] for b in state]
        state = [state[i] ^ round_keys[rnd][i] for i in range(16)]
        # InvMixColumns
        mixed = [0] * 16
        for col in range(4):
            a0, a1, a2, a3 = state[col * 4 : col * 4 + 4]
            mixed[col * 4 + 0] = _mul(a0, 14) ^ _mul(a1, 11) ^ _mul(a2, 13) ^ _mul(a3, 9)
            mixed[col * 4 + 1] = _mul(a0, 9) ^ _mul(a1, 14) ^ _mul(a2, 11) ^ _mul(a3, 13)
            mixed[col * 4 + 2] = _mul(a0, 13) ^ _mul(a1, 9) ^ _mul(a2, 14) ^ _mul(a3, 11)
            mixed[col * 4 + 3] = _mul(a0, 11) ^ _mul(a1, 13) ^ _mul(a2, 9) ^ _mul(a3, 14)
        state = mixed
    # 最后一轮
    state = [
        state[0], state[13], state[10], state[7],
        state[4], state[1], state[14], state[11],
        state[8], state[5], state[2], state[15],
        state[12], state[9], state[6], state[3],
    ]
    state = [INV_SBOX[b] for b in state]
    state = [state[i] ^ round_keys[0][i] for i in range(16)]
    return bytes(state)


def decrypt_ecb_pure(cipher: bytes, key: bytes) -> bytes:
    if len(cipher) % 16:
        raise ValueError("密文长度必须是 16 的倍数")
    round_keys = _expand_key(key)
    return b"".join(
        _decrypt_block(cipher[i : i + 16], round_keys) for i in range(0, len(cipher), 16)
    )


def decrypt_ecb(cipher: bytes, key: bytes) -> bytes:
    """优先走现成库，失败回退纯 Python。"""
    if len(cipher) % 16:
        raise ValueError("密文长度必须是 16 的倍数")
    try:  # pycryptodomex
        from Cryptodome.Cipher import AES  # type: ignore

        return AES.new(key, AES.MODE_ECB).decrypt(cipher)
    except Exception:
        pass
    try:  # pycryptodome
        from Crypto.Cipher import AES  # type: ignore

        return AES.new(key, AES.MODE_ECB).decrypt(cipher)
    except Exception:
        pass
    return decrypt_ecb_pure(cipher, key)


def decrypt_unipus_payload(payload: str, k: str, key_prefix: str = "1a2b3c4d") -> str:
    """解开 `unipus.<hex>` 形式的数据，返回 UTF-8 文本。"""
    raw = (payload or "").strip()
    if raw.startswith("unipus."):
        raw = raw[len("unipus.") :]
    plain = decrypt_ecb(bytes.fromhex(raw), (key_prefix + (k or "")).encode("utf-8"))
    return plain.rstrip(b"\x00").decode("utf-8", errors="replace")
