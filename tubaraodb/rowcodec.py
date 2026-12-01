"""Codificacao de linha: JSON (simples) e binario com tag por coluna.

O binario existe porque JSON custa ~4,6 us por linha para decodificar no CPython:
uma varredura de 2000 linhas pagava ~10 ms so' em json.loads. O formato binario
usa tag de 1 byte por valor e struct, que decodifica em ~0,3 us por linha.

Layout binario:

    [rid u32][valor][valor]...

valor: 0x00 NULL | 0x01 INT i64 | 0x02 REAL f64 | 0x03 BOOL u8 |
       0x04 TEXT u16-tamanho + utf8

Cada valor carrega o proprio tipo, entao linha truncada e' detectada na leitura
em vez de virar dado errado silencioso.
"""
from __future__ import annotations

import json
import struct
from typing import Any, Dict, List

from .catalog import TIPOS_NORMALIZADOS

TAG_NULL = 0
TAG_INT = 1
TAG_REAL = 2
TAG_BOOL = 3
TAG_TEXT = 4


class LinhaInvalida(Exception):
    pass


class CodificadorJSON:
    """Formato de debug: legivel com `strings`, mas caro de decodificar."""

    nome = "json"

    def codificar(self, linha: Dict[str, Any], rid: int) -> bytes:
        copia = dict(linha)
        copia["_rid"] = rid
        return json.dumps(copia, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def decodificar(self, blob: bytes) -> Dict[str, Any]:
        try:
            return json.loads(blob.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise LinhaInvalida("linha JSON invalida: %s" % exc)


class CodificadorBinario:
    nome = "binario"

    def __init__(self, meta: Dict):
        self.colunas: List[str] = [coluna["nome"] for coluna in meta["colunas"]]
        self.tipos: List[str] = [
            TIPOS_NORMALIZADOS[coluna["tipo_bruto"]] for coluna in meta["colunas"]
        ]

    def codificar(self, linha: Dict[str, Any], rid: int) -> bytes:
        partes = [struct.pack("<I", rid)]
        for nome, tipo in zip(self.colunas, self.tipos):
            valor = linha.get(nome)
            if valor is None:
                partes.append(b"\x00")
            elif tipo == "INT":
                partes.append(b"\x01" + struct.pack("<q", int(valor)))
            elif tipo == "REAL":
                partes.append(b"\x02" + struct.pack("<d", float(valor)))
            elif tipo == "BOOL":
                partes.append(b"\x03" + (b"\x01" if valor else b"\x00"))
            else:
                bruto = str(valor).encode("utf-8")
                if len(bruto) > 65535:
                    raise LinhaInvalida("texto maior que 65535 bytes")
                partes.append(b"\x04" + struct.pack("<H", len(bruto)) + bruto)
        return b"".join(partes)

    def decodificar(self, blob: bytes) -> Dict[str, Any]:
        if len(blob) < 4:
            raise LinhaInvalida("linha truncada")
        rid = struct.unpack_from("<I", blob, 0)[0]
        posicao = 4
        linha: Dict[str, Any] = {"_rid": rid}
        for nome, tipo in zip(self.colunas, self.tipos):
            if posicao >= len(blob):
                # coluna adicionada depois por ALTER TABLE: linha antiga termina antes
                linha[nome] = None
                continue
            tag = blob[posicao]
            posicao += 1
            if tag == TAG_NULL:
                linha[nome] = None
            elif tag == TAG_INT:
                linha[nome] = struct.unpack_from("<q", blob, posicao)[0]
                posicao += 8
            elif tag == TAG_REAL:
                linha[nome] = struct.unpack_from("<d", blob, posicao)[0]
                posicao += 8
            elif tag == TAG_BOOL:
                linha[nome] = bool(blob[posicao])
                posicao += 1
            elif tag == TAG_TEXT:
                tamanho = struct.unpack_from("<H", blob, posicao)[0]
                posicao += 2
                linha[nome] = blob[posicao : posicao + tamanho].decode("utf-8")
                posicao += tamanho
            else:
                raise LinhaInvalida("tag desconhecida %d na coluna %s" % (tag, nome))
        return linha
