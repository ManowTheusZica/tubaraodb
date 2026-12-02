"""Pager: paginas de tamanho fixo em um arquivo unico, com checksum por pagina.

Layout do arquivo:

    pagina 0 ......... cabecalho do banco (magic, page_size, n_paginas, lsn)
    pagina 1 ......... catalogo (JSON)
    pagina 2..N ...... dados (heap das tabelas)

Cada pagina tem 4 bytes de CRC32 no inicio, calculado sobre o resto. Ler uma
pagina que nao bate o checksum levanta PageCorrompida em vez de devolver lixo:
erro de disco tem que aparecer, nao virar resposta errada.

Toda escrita passa pelo WAL antes de tocar o arquivo (write-ahead), ver wal.py.
"""
from __future__ import annotations

import json
import os
import struct
import time
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import List, Optional

PAGE_SIZE = 4096
MAGIC = b"TUBARAO1"
CABECALHO_FORMATO = "<8sIIQ"  # magic, page_size, n_paginas, lsn
CABECALHO_TAM = struct.calcsize(CABECALHO_FORMATO)

PAGINA_CABECALHO = 0
PAGINA_CATALOGO = 1
PRIMEIRA_PAGINA_LIVRE = 2


class PageCorrompida(Exception):
    """Checksum nao bateu: o conteudo em disco nao e' o que foi gravado."""


class DatabaseInvalido(Exception):
    """Arquivo nao parece um banco do TubaraoDB."""


def _crc(dados: bytes) -> int:
    return zlib.crc32(dados) & 0xFFFFFFFF


class Pager:
    def __init__(self, caminho, page_size: int = PAGE_SIZE):
        self.caminho = Path(caminho)
        self.page_size = page_size
        self.n_paginas = 0
        self.lsn = 0
        self._cache = OrderedDict()
        self._cache_max = 2048
        # ganchos usados pelo engine para transacao (imagem anterior das paginas)
        self.ao_ler = None
        self.ao_alocar = None
        # snapshot de leitura (BEGIN SNAPSHOT): imagem congelada das paginas
        self._snapshot = None
        # paginas livres voltam a ser usadas (free list guardada no cabecalho)
        self.livres: List[int] = []
        novo = not self.caminho.exists() or self.caminho.stat().st_size == 0
        self.arquivo = open(self.caminho, "r+b" if not novo else "w+b")
        if novo:
            self._inicializar()
        else:
            self._ler_cabecalho()
            self._ler_lista_livre()

    # ------------------------------------------------------------ ciclo de vida

    def _inicializar(self) -> None:
        self.n_paginas = PRIMEIRA_PAGINA_LIVRE
        self.lsn = 0
        self.arquivo.seek(0)
        self.arquivo.write(bytearray(self.page_size * PRIMEIRA_PAGINA_LIVRE))
        self.arquivo.flush()
        # pagina 0 (cabecalho) e pagina 1 (catalogo) nascem com CRC valido:
        # pagina zerada sem CRC daria PageCorrompida no primeiro open
        self.escrever(PAGINA_CABECALHO, self.cabecalho_bytes())
        self.escrever(PAGINA_CATALOGO, pagina_nova(self.page_size))
        self.sincronizar()

    def _ler_cabecalho(self) -> None:
        self.arquivo.seek(0)
        bruto = self.arquivo.read(self.page_size)
        if len(bruto) < 4 + CABECALHO_TAM:
            raise DatabaseInvalido("arquivo curto demais para ser um banco")
        magic, page_size, n_paginas, lsn = struct.unpack(
            CABECALHO_FORMATO, bruto[4 : 4 + CABECALHO_TAM]
        )
        if magic != MAGIC:
            raise DatabaseInvalido("magic invalido: nao e' um banco TubaraoDB")
        if page_size != self.page_size:
            raise DatabaseInvalido(
                "page_size do arquivo (%d) difere do configurado (%d)"
                % (page_size, self.page_size)
            )
        self.n_paginas = n_paginas
        self.lsn = lsn

    def recarregar(self) -> None:
        """Relê cabecalho e lista livre: outro processo pode ter commitado."""
        self._cache.clear()
        self._ler_cabecalho()
        self._ler_lista_livre()

    def _ler_lista_livre(self) -> None:
        try:
            self.arquivo.seek(4 + CABECALHO_TAM)
            bruto = self.arquivo.read(self.page_size)
            if len(bruto) < 4:
                return
            tamanho = struct.unpack_from("<I", bruto, 0)[0]
            if tamanho == 0 or tamanho > self.page_size - 8:
                return
            dados = json.loads(bruto[4 : 4 + tamanho].decode("utf-8"))
            self.livres = [int(pid) for pid in dados.get("livres", [])]
        except (ValueError, UnicodeDecodeError, OSError):
            self.livres = []

    def liberar(self, page_id: int) -> None:
        """Devolve a pagina para a lista livre: a proxima alocacao usa ela."""
        if page_id < PRIMEIRA_PAGINA_LIVRE or page_id in self.livres:
            return
        self.livres.append(int(page_id))

    def lsn_em_disco(self) -> int:
        self.arquivo.seek(4)
        bruto = self.arquivo.read(CABECALHO_TAM)
        if len(bruto) < CABECALHO_TAM:
            return -1
        _magic, _tam, _n, lsn = struct.unpack(CABECALHO_FORMATO, bruto)
        return lsn

    def snapshot_otimista(self, tentativas: int = 8) -> int:
        """Retrato consistente sem segurar trava: copia e confere o LSN.

        Se outro processo commitou no meio da copia, o LSN muda e a copia e'
        refeita. Custa uma leitura completa do arquivo, mas nao bloqueia
        escritor (e' o preco de nao ter MVCC por versao).
        """
        for tentativa in range(tentativas):
            antes = self.lsn_em_disco()
            congelado = {}
            for page_id in range(self.n_paginas):
                # comprime: um retrato de 10 MB de paginas ocupa ~2 MB de RAM
                congelado[page_id] = zlib.compress(bytes(self.ler(page_id)), 1)
            depois = self.lsn_em_disco()
            if antes == depois:
                self._snapshot = congelado
                return len(congelado)
            time.sleep(0.01 * (tentativa + 1))
        raise OSError("banco mudando demais: nao deu para tirar snapshot consistente")

    def fechar(self) -> None:
        self._cache.clear()
        if not self.arquivo.closed:
            self.arquivo.flush()
            os.fsync(self.arquivo.fileno())
            self.arquivo.close()

    # ------------------------------------------------------------------ leitura

    def iniciar_snapshot(self) -> int:
        """Congela o estado atual copiando as paginas para a memoria.

        Custa `n_paginas * page_size` de RAM, mas garante que duas consultas
        seguidas na mesma sessao vejam exatamente o mesmo banco, mesmo que
        outro processo escreva no meio. Nao e' MVCC: e' retrato completo.
        """
        return self.snapshot_otimista()

    def encerrar_snapshot(self) -> None:
        self._snapshot = None
        self._cache.clear()  # o cache guardava paginas do retrato congelado

    def em_snapshot(self) -> bool:
        return self._snapshot is not None

    def ler(self, page_id: int) -> bytearray:
        if self._snapshot is not None:
            if page_id not in self._snapshot:
                raise IndexError("pagina %d nao existe no snapshot" % page_id)
            return bytearray(zlib.decompress(self._snapshot[page_id]))
        if page_id < 0 or page_id >= self.n_paginas:
            raise IndexError("pagina %d fora do arquivo (%d paginas)" % (page_id, self.n_paginas))
        em_cache = self._cache.get(page_id)
        if em_cache is not None:
            self._cache.move_to_end(page_id)  # LRU: quem foi usado agora e' o mais recente
            if self.ao_ler is not None:
                self.ao_ler(page_id, em_cache)
            return bytearray(em_cache)
        self.arquivo.seek(page_id * self.page_size)
        bruto = self.arquivo.read(self.page_size)
        if len(bruto) != self.page_size:
            raise PageCorrompida("pagina %d truncada" % page_id)
        dados = bytearray(bruto)
        esperado = struct.unpack("<I", bytes(dados[:4]))[0]
        if _crc(bytes(dados[4:])) != esperado:
            raise PageCorrompida("checksum da pagina %d nao confere" % page_id)
        self._guardar_no_cache(page_id, dados)
        return dados

    def _guardar_no_cache(self, page_id: int, dados: bytearray) -> None:
        """Guarda no cache com politica LRU: cheio, sai a pagina usada ha mais tempo."""
        self._cache[page_id] = bytearray(dados)
        self._cache.move_to_end(page_id)
        while len(self._cache) > self._cache_max:
            self._cache.popitem(last=False)

    # ------------------------------------------------------------------ escrita

    def escrever(self, page_id: int, dados: bytearray) -> bytearray:
        """Grava a pagina ja com o CRC recalculado. Nao faz fsync (quem manda e' o WAL)."""
        if len(dados) != self.page_size:
            raise ValueError("pagina precisa ter exatamente %d bytes" % self.page_size)
        struct.pack_into("<I", dados, 0, _crc(bytes(dados[4:])))
        self.arquivo.seek(page_id * self.page_size)
        self.arquivo.write(dados)
        self._guardar_no_cache(page_id, dados)
        return dados

    def alocar(self) -> int:
        """Reserva uma pagina: reaproveita a lista livre antes de crescer o arquivo."""
        if self.livres:
            page_id = self.livres.pop()
            self.arquivo.seek(page_id * self.page_size)
            self.arquivo.write(pagina_nova(self.page_size))
            self._cache.pop(page_id, None)
            self.escrever(PAGINA_CABECALHO, self.cabecalho_bytes())
            return page_id
        page_id = self.n_paginas
        self.n_paginas += 1
        if self.ao_alocar is not None:
            self.ao_alocar(page_id)
        self.arquivo.seek(page_id * self.page_size)
        # pagina alocada nasce com CRC valido: zerada sem CRC pareceria corrompida
        self.arquivo.write(pagina_nova(self.page_size))
        # mantem o contador visivel para quem abre o arquivo sem passar pelo
        # engine; paginas alocadas e nao usadas nascem zeradas e sao inofensivas
        self.escrever(PAGINA_CABECALHO, self.cabecalho_bytes())
        return page_id

    def cabecalho_bytes(self) -> bytearray:
        """Imagem da pagina 0 com contador de paginas e LSN atuais."""
        dados = bytearray(self.page_size)
        # o offset 4 respeita o CRC no inicio da pagina
        struct.pack_into(
            CABECALHO_FORMATO, dados, 4, MAGIC, self.page_size, self.n_paginas, self.lsn
        )
        extra = json.dumps({"livres": self.livres}, separators=(",", ":")).encode("utf-8")
        struct.pack_into("<I", dados, 4 + CABECALHO_TAM, len(extra))
        dados[4 + CABECALHO_TAM + 4 : 4 + CABECALHO_TAM + 4 + len(extra)] = extra
        struct.pack_into("<I", dados, 0, _crc(bytes(dados[4:])))
        return dados

    def sincronizar(self) -> None:
        self.arquivo.flush()
        os.fsync(self.arquivo.fileno())


def pagina_nova(page_size: int = PAGE_SIZE) -> bytearray:
    """Pagina zerada com CRC valido (o CRC de 4 bytes zerados nao e' zero)."""
    dados = bytearray(page_size)
    struct.pack_into("<I", dados, 0, _crc(bytes(dados[4:])))
    return dados


def checar_pagina(dados: bytes, page_id: int = -1) -> bool:
    if len(dados) < 4:
        return False
    esperado = struct.unpack("<I", dados[:4])[0]
    return _crc(dados[4:]) == esperado


def paginas_inteiras(caminho, page_size: int = PAGE_SIZE) -> List[int]:
    """Ids das paginas com checksum valido. Usado pelo comando `tubarao check`."""
    caminho = Path(caminho)
    tamanho = caminho.stat().st_size
    total = tamanho // page_size
    boas = []
    with open(caminho, "rb") as arquivo:
        for page_id in range(total):
            bruto = arquivo.read(page_size)
            if len(bruto) != page_size:
                break
            if checar_pagina(bruto, page_id):
                boas.append(page_id)
    return boas
