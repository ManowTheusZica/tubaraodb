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

_INT = struct.Struct("<q")
_REAL = struct.Struct("<d")
_U32 = struct.Struct("<I")
_U16 = struct.Struct("<H")

TAG_NULL = 0
TAG_INT = 1
TAG_REAL = 2
TAG_BOOL = 3
TAG_TEXT = 4


class LinhaInvalida(Exception):
    pass


def _converter(valor: Any, tipo: str) -> Any:
    if valor is None:
        return None
    if tipo == "INT":
        return int(valor)
    if tipo == "REAL":
        return float(valor)
    if tipo == "BOOL":
        return bool(valor)
    return str(valor)


class CodificadorJSON:
    """Formato de debug: legivel com `strings`, mas caro de decodificar."""

    nome = "json"

    def codificar(self, linha: Dict[str, Any], rid: int) -> bytes:
        copia = dict(linha)
        copia["_rid"] = rid
        return json.dumps(copia, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def decodificar(self, blob: bytes) -> Dict[str, Any]:
        tamanho_total = len(blob)
        if tamanho_total < 4:
            raise LinhaInvalida("linha truncada")
        rid = _U32.unpack_from(blob, 0)[0]
        posicao = 4
        linha: Dict[str, Any] = {}
        colunas = self.colunas
        padroes = self.padroes
        tipos = self.tipos
        for indice in range(len(colunas)):
            nome = colunas[indice]
            if posicao >= tamanho_total:
                linha[nome] = _converter(padroes[indice], tipos[indice])
                continue
            tag = blob[posicao]
            posicao += 1
            if tag == 0:
                linha[nome] = None
            elif tag == 1:
                linha[nome] = _INT.unpack_from(blob, posicao)[0]
                posicao += 8
            elif tag == 2:
                linha[nome] = _REAL.unpack_from(blob, posicao)[0]
                posicao += 8
            elif tag == 3:
                linha[nome] = blob[posicao] == 1
                posicao += 1
            elif tag == 4:
                if posicao + 2 > tamanho_total:
                    raise LinhaInvalida("linha truncada em %s" % nome)
                tamanho_valor = _U16.unpack_from(blob, posicao)[0]
                posicao += 2
                fim_valor = posicao + tamanho_valor
                if fim_valor > tamanho_total:
                    raise LinhaInvalida("texto truncado em %s" % nome)
                linha[nome] = blob[posicao:fim_valor].decode("utf-8")
                posicao = fim_valor
            else:
                raise LinhaInvalida("tag desconhecida %d em %s" % (tag, nome))
        linha["_rid"] = rid
        return linha



def _converter(valor: Any, tipo: str) -> Any:
    if valor is None:
        return None
    if tipo == "INT":
        return int(valor)
    if tipo == "REAL":
        return float(valor)
    if tipo == "BOOL":
        return bool(valor)
    return str(valor)


class CodificadorJSON:
    """Formato de debug: legivel com `strings`, mas caro de decodificar."""

    nome = "json"

    def codificar(self, linha: Dict[str, Any], rid: int) -> bytes:
        copia = dict(linha)
        copia["_rid"] = rid
        return json.dumps(copia, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def decodificar(self, blob: bytes) -> Dict[str, Any]:
        tamanho_total = len(blob)
        if tamanho_total < 4:
            raise LinhaInvalida("linha truncada")
        unpack = struct.unpack_from
        rid = unpack("<I", blob, 0)[0]
        posicao = 4
        linha: Dict[str, Any] = {}
        colunas = self.colunas
        padroes = self.padroes
        tipos = self.tipos
        for indice in range(len(colunas)):
            nome = colunas[indice]
            if posicao >= tamanho_total:
                linha[nome] = _converter(padroes[indice], tipos[indice])
                continue
            tag = blob[posicao]
            posicao += 1
            if tag == 0:
                linha[nome] = None
            elif tag == 1:
                linha[nome] = unpack("<q", blob, posicao)[0]
                posicao += 8
            elif tag == 2:
                linha[nome] = unpack("<d", blob, posicao)[0]
                posicao += 8
            elif tag == 3:
                linha[nome] = blob[posicao] == 1
                posicao += 1
            elif tag == 4:
                if posicao + 2 > tamanho_total:
                    raise LinhaInvalida("linha truncada em %s" % nome)
                tamanho_valor = unpack("<H", blob, posicao)[0]
                posicao += 2
                fim_valor = posicao + tamanho_valor
                if fim_valor > tamanho_total:
                    raise LinhaInvalida("texto truncado em %s" % nome)
                linha[nome] = blob[posicao:fim_valor].decode("utf-8")
                posicao = fim_valor
            else:
                raise LinhaInvalida("tag desconhecida %d em %s" % (tag, nome))
        linha["_rid"] = rid
        return linha



def _converter(valor: Any, tipo: str) -> Any:
    if valor is None:
        return None
    if tipo == "INT":
        return int(valor)
    if tipo == "REAL":
        return float(valor)
    if tipo == "BOOL":
        return bool(valor)
    return str(valor)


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
        self.padroes: List[Any] = [coluna.get("default") for coluna in meta["colunas"]]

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
        for indice, (nome, tipo) in enumerate(zip(self.colunas, self.tipos)):
            if posicao >= len(blob):
                # coluna adicionada depois por ALTER TABLE: a linha antiga termina
                # antes. O valor e' o DEFAULT da coluna (nao reescrevemos a tabela).
                linha[nome] = _converter(self.padroes[indice], tipo)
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
