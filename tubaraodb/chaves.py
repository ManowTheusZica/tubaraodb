"""Codec de chaves: transforma valor tipado em bytes que ordenam corretamente.

A B+tree nao sabe o que e' INT ou TEXT: ela so' compara bytes. Se o codec nao
preservar a ordem, o indice devolve resultado errado sem dar erro - o pior tipo
de bug. Por isso:

    INT    -> i64 com o bit de sinal invertido (unsigned big-endian)
    REAL   -> double com o mesmo truque, entao -2.0 < -0.5 < 0.0 < 1e9
    TEXT   -> utf-8 (ordem de bytes = ordem de codepoint para ASCII/Latin-1)
    BOOL   -> 1 byte

O truque do sinal e' o mesmo que o SQLite usa em registro de indice: inverte o
bit mais alto para que negativos venham antes de zero, e nao depois.
"""
from __future__ import annotations

import struct
from typing import Any

SINAL = 0x8000000000000000


def _int(chave: int) -> bytes:
    return struct.pack(">Q", (int(chave) & 0xFFFFFFFFFFFFFFFF) ^ SINAL)


def _real(chave: float) -> bytes:
    bruto = struct.unpack(">Q", struct.pack(">d", float(chave)))[0]
    if bruto & SINAL:
        bruto = ~bruto & 0xFFFFFFFFFFFFFFFF
    else:
        bruto |= SINAL
    return struct.pack(">Q", bruto)


def codificar(valor: Any, tipo: str) -> bytes:
    if valor is None:
        raise ValueError("chave de indice nao aceita NULL")
    tipo = (tipo or "").upper()
    if tipo == "INT":
        return _int(valor)
    if tipo == "REAL":
        return _real(valor)
    if tipo == "BOOL":
        return b"\x01" if valor else b"\x00"
    if tipo == "TEXT":
        return str(valor).encode("utf-8")
    raise ValueError("tipo de chave desconhecido: %s" % tipo)


# limites usados em busca por faixa aberta
MENOR_INT = codificar(-(2 ** 63), "INT")
MAIOR_INT = codificar(2 ** 63 - 1, "INT")


def rid_bytes(rid: int) -> bytes:
    """Sufixo de 8 bytes que desempata chaves repetidas de indice secundario."""
    return _int(rid)


def compor(valor_bruto: bytes, rid: int) -> bytes:
    """Chave fisica da arvore: valor + rid, sempre unica.

    Sem o rid, dois registros com o mesmo saldo viram a mesma chave e a remocao
    de um apaga o outro. Com o sufixo, a chave e' unica e a busca por valor vira
    varredura de prefixo.
    """
    return valor_bruto + rid_bytes(rid)


def limites_prefixo(prefixo: bytes) -> tuple:
    """Faixa fechada que cobre exatamente as chaves com esse prefixo."""
    return prefixo + b"\x00" * 8, prefixo + b"\xff" * 8

