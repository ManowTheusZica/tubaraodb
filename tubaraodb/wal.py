"""Write-ahead log fisico: imagem de pagina + marcador de commit + CRC.

Fluxo de um commit:

    1. paginas sujas vao para o WAL, seguidas de um marcador de COMMIT, e recebem fsync
    2. so' depois as paginas sao escritas no arquivo do banco
    3. checkpoint trunca o WAL

O marcador de commit e' o que garante atomicidade: o redo so' aplica as paginas
de um lote quando encontra o COMMIT correspondente. Se a queda acontecer no meio
da escrita do lote, o replay encontra registros validos sem marcador, descarta
tudo e o comando simplesmente nao aconteceu - nunca meio comando.

Registro de pagina:  [page_id u32][tamanho u32][crc32 u32][imagem page_size]
Marcador de commit:  [0xFFFFFFFF u32][0 u32][0 u32]

Nao existe undo: transacao abortada e' simplesmente nao gravada no WAL.
"""
from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

CABECALHO_WAL = "<III"  # page_id, tamanho, crc32
CABECALHO_TAM = struct.calcsize(CABECALHO_WAL)
MARCADOR_COMMIT = 0xFFFFFFFF


def _crc(dados: bytes) -> int:
    return zlib.crc32(dados) & 0xFFFFFFFF


class WAL:
    def __init__(self, caminho, page_size: int, sincronizar: bool = True):
        self.caminho = Path(caminho)
        self.page_size = page_size
        self.sincronizar_cada_commit = sincronizar
        self.arquivo = open(self.caminho, "ab")
        self.bytes_escritos = self.arquivo.tell()

    # ------------------------------------------------------------------ escrita

    def registrar(self, page_id: int, dados: bytes) -> None:
        if len(dados) != self.page_size:
            raise ValueError("imagem de pagina com tamanho errado")
        cabecalho = struct.pack(CABECALHO_WAL, page_id, len(dados), _crc(dados))
        self.arquivo.write(cabecalho)
        self.arquivo.write(dados)
        self.bytes_escritos += CABECALHO_TAM + len(dados)

    def marcar_commit(self) -> None:
        self.arquivo.write(struct.pack(CABECALHO_WAL, MARCADOR_COMMIT, 0, 0))
        self.bytes_escritos += CABECALHO_TAM

    def registrar_lote(self, paginas: Dict[int, bytes]) -> int:
        for page_id in sorted(paginas):
            self.registrar(page_id, bytes(paginas[page_id]))
        self.marcar_commit()
        self.arquivo.flush()
        if self.sincronizar_cada_commit:
            os.fsync(self.arquivo.fileno())
        return len(paginas)

    def limpar(self) -> None:
        """Checkpoint: as paginas ja' estao no arquivo do banco, o WAL pode sumir."""
        self.arquivo.close()
        with open(self.caminho, "wb"):
            pass
        self.arquivo = open(self.caminho, "ab")
        self.bytes_escritos = 0

    def fechar(self) -> None:
        if not self.arquivo.closed:
            self.arquivo.flush()
            os.fsync(self.arquivo.fileno())
            self.arquivo.close()

    # ---------------------------------------------------------------- leitura

    def registros(self) -> Iterator[Tuple[int, bytes]]:
        """Registros validos ate o primeiro invalido/truncado (torn write).

        Marcador de commit aparece como (MARCADOR_COMMIT, b"").
        """
        if not self.caminho.exists():
            return
        with open(self.caminho, "rb") as arquivo:
            while True:
                cabecalho = arquivo.read(CABECALHO_TAM)
                if len(cabecalho) < CABECALHO_TAM:
                    return
                page_id, tamanho, crc = struct.unpack(CABECALHO_WAL, cabecalho)
                if page_id == MARCADOR_COMMIT:
                    if tamanho != 0 or crc != 0:
                        return
                    yield MARCADOR_COMMIT, b""
                    continue
                if tamanho != self.page_size:
                    return
                dados = arquivo.read(tamanho)
                if len(dados) < tamanho:
                    return
                if _crc(dados) != crc:
                    return
                yield page_id, dados

    def recuperar(self, pager) -> int:
        """Reaplica lotes commitados. Lote sem COMMIT no fim e' descartado."""
        pendentes: List[Tuple[int, bytes]] = []
        aplicadas = 0
        for page_id, dados in self.registros():
            if page_id == MARCADOR_COMMIT:
                for alvo, imagem in pendentes:
                    while alvo >= pager.n_paginas:
                        pager.n_paginas += 1
                    pager.escrever(alvo, bytearray(imagem))
                    aplicadas += 1
                pendentes = []
            else:
                pendentes.append((page_id, dados))
        if aplicadas:
            pager.sincronizar()
        self.limpar()
        return aplicadas
