"""Heap de tabela em paginas com slot directory ("slotted page").

Cada pagina guarda varios registros de tamanho variavel:

    [crc 4][next_page 4][n_slots 2][free_start 2][free_end 2][slots...][ ... dados ...]

`slots` cresce para cima (offset, tamanho) e os registros crescem para baixo.
Remover um registro so' zera o slot, entao o espaco e' reaproveitado na proxima
compactacao. E' o mesmo desenho usado em SQLite/Postgres: mover bytes e' caro,
mexer em 4 bytes no slot e' barato.

Registro e' JSON em UTF-8 com o campo `_rid` (rowid da tabela). JSON custa
espaco e CPU comparado a formato binario, mas deixa o arquivo inspecionavel com
`strings` e o schema evoluir sem reescrever pagina. Trocar por binario e' otimizacao
de v1, nao de v0.
"""
from __future__ import annotations

import struct
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .pager import PAGE_SIZE, Pager, pagina_nova
from .rowcodec import CodificadorJSON, LinhaInvalida

BASE = 8  # crc (4) + next_page (4)
CABECALHO = 6  # n_slots (2) + free_start (2) + free_end (2)
SLOT = 4  # offset (2) + tamanho (2)
REGISTRO_MIN = 1


class PaginaCheia(Exception):
    pass


class PaginaHeap:
    def __init__(self, pager: Pager, page_id: int, dados: Optional[bytearray] = None):
        self.pager = pager
        self.page_id = page_id
        if dados is None:
            dados = pager.ler(page_id)
        self.dados = bytearray(dados)
        if self._n_slots() == 0 and self._free_end() == 0:
            self._configurar()

    # ------------------------------------------------------------- cabecalho

    @classmethod
    def nova(cls, pager: Pager) -> "PaginaHeap":
        page_id = pager.alocar()
        return cls(pager, page_id, pagina_nova())

    def _n_slots(self) -> int:
        return struct.unpack_from("<H", self.dados, BASE)[0]

    def _set_n_slots(self, valor: int) -> None:
        struct.pack_into("<H", self.dados, BASE, valor)

    def _free_start(self) -> int:
        return struct.unpack_from("<H", self.dados, BASE + 2)[0]

    def _set_free_start(self, valor: int) -> None:
        struct.pack_into("<H", self.dados, BASE + 2, valor)

    def _free_end(self) -> int:
        return struct.unpack_from("<H", self.dados, BASE + 4)[0]

    def _set_free_end(self, valor: int) -> None:
        struct.pack_into("<H", self.dados, BASE + 4, valor)

    def _configurar(self) -> None:
        self._set_n_slots(0)
        self._set_free_start(BASE + CABECALHO)
        self._set_free_end(self.pager.page_size)

    @property
    def next_page(self) -> int:
        return struct.unpack_from("<I", self.dados, 4)[0]

    @next_page.setter
    def next_page(self, valor: int) -> None:
        struct.pack_into("<I", self.dados, 4, valor)

    def livres(self) -> int:
        return self._free_end() - self._free_start() - SLOT

    # ---------------------------------------------------------------- slots

    def _slot_pos(self, slot: int) -> int:
        return BASE + CABECALHO + slot * SLOT

    def ler(self, slot: int) -> Optional[bytes]:
        if slot < 0 or slot >= self._n_slots():
            return None
        offset, tamanho = struct.unpack_from("<HH", self.dados, self._slot_pos(slot))
        if offset == 0 or tamanho == 0:
            return None
        return bytes(self.dados[offset : offset + tamanho])

    def remover(self, slot: int) -> bool:
        if self.ler(slot) is None:
            return False
        struct.pack_into("<HH", self.dados, self._slot_pos(slot), 0, 0)
        return True

    def inserir(self, blob: bytes) -> int:
        if len(blob) < REGISTRO_MIN:
            raise ValueError("registro vazio")
        if self.livres() < len(blob):
            self.compactar()
        if self.livres() < len(blob):
            raise PaginaCheia("sem espaco para %d bytes" % len(blob))

        slot = self._n_slots()
        novo_end = self._free_end() - len(blob)
        self.dados[novo_end : novo_end + len(blob)] = blob
        struct.pack_into("<HH", self.dados, self._slot_pos(slot), novo_end, len(blob))
        self._set_n_slots(slot + 1)
        self._set_free_end(novo_end)
        self._set_free_start(self._free_start() + SLOT)
        return slot

    def compactar(self) -> None:
        """Reescreve os registros vivos do fim para o comeco, sem buracos."""
        vivos = [(slot, self.ler(slot)) for slot in range(self._n_slots())]
        vivos = [(slot, blob) for slot, blob in vivos if blob is not None]

        self._configurar()
        for slot, blob in vivos:
            # preserva a posicao do slot (ordem de chegada), mas reescreve o dado
            self._set_n_slots(slot + 1)
            self._set_free_start(BASE + CABECALHO + (slot + 1) * SLOT)
            novo_end = self._free_end() - len(blob)
            self.dados[novo_end : novo_end + len(blob)] = blob
            struct.pack_into("<HH", self.dados, self._slot_pos(slot), novo_end, len(blob))
            self._set_free_end(novo_end)

    def itens(self) -> Iterator[Tuple[int, bytes]]:
        for slot in range(self._n_slots()):
            blob = self.ler(slot)
            if blob is not None:
                yield slot, blob


class Tabela:
    """Acesso ao heap fisico de uma tabela, guiado pelo metadado do catalogo.

    rid = (page_id << 16) | slot. Endereco fisico direto: localizar, atualizar e
    remover custam uma leitura de pagina em vez de uma varredura. E' o que faz o
    indice B+tree valer a pena - ele guarda rids e a busca termina numa pagina.
    """

    def __init__(self, pager: Pager, meta: Dict, codificador: Any = None):
        self.pager = pager
        self.meta = meta
        self.codificador = codificador if codificador is not None else CodificadorJSON()
        self.paginas_sujas: Dict[int, bytearray] = {}
        # cache de linha decodificada: evita decodificar de novo o mesmo rid
        self._cache_linhas: Dict[int, Dict] = {}
        self._cache_max = 4096

    # ------------------------------------------------------------------ ajuda

    @property
    def raiz(self) -> int:
        return self.meta["heap_root"]

    @property
    def ultima(self) -> int:
        return self.meta.get("last_page") or self.raiz

    def compactar(self) -> None:
        """Reescreve cada pagina sem os bytes mortos (slots apagados)."""
        for page_id in self.paginas():
            pagina = self._carregar(page_id)
            pagina.compactar()
            self._marcar(pagina)

    def paginas(self) -> List[int]:
        """Cadeia de paginas do heap (para free list no DROP TABLE)."""
        ids = []
        page_id = self.meta["heap_root"]
        vistos = set()
        while page_id and page_id not in vistos:
            vistos.add(page_id)
            ids.append(page_id)
            page_id = self._carregar(page_id).next_page
        return ids

    def _carregar(self, page_id: int) -> PaginaHeap:
        if page_id in self.paginas_sujas:
            return PaginaHeap(self.pager, page_id, self.paginas_sujas[page_id])
        return PaginaHeap(self.pager, page_id)

    def _marcar(self, pagina: PaginaHeap) -> None:
        self.paginas_sujas[pagina.page_id] = pagina.dados
        self.meta["last_page"] = pagina.page_id

    def _cadeia(self) -> Iterator[PaginaHeap]:
        page_id = self.raiz
        vistos = set()
        while page_id and page_id not in vistos:
            vistos.add(page_id)
            pagina = self._carregar(page_id)
            yield pagina
            page_id = pagina.next_page

    @staticmethod
    def rid_de(page_id: int, slot: int) -> int:
        return (page_id << 16) | slot

    # ------------------------------------------------------------------ dados

    def registros(self) -> Iterator[Tuple[int, Dict]]:
        for pagina in self._cadeia():
            for slot, blob in pagina.itens():
                try:
                    linha = self.codificador.decodificar(blob)
                except (LinhaInvalida, ValueError, UnicodeDecodeError):
                    continue
                rid = self.rid_de(pagina.page_id, slot)
                linha["_rid"] = rid
                yield rid, linha

    def _gravar(self, blob: bytes) -> Tuple[int, int]:
        """Grava o blob na primeira pagina com espaco e devolve (page_id, slot)."""
        ultima = self._carregar(self.ultima)
        try:
            slot = ultima.inserir(blob)
        except PaginaCheia:
            pass
        else:
            self._marcar(ultima)
            return ultima.page_id, slot

        for pagina in self._cadeia():
            if pagina.page_id == ultima.page_id:
                continue
            try:
                slot = pagina.inserir(blob)
            except PaginaCheia:
                continue
            self._marcar(pagina)
            return pagina.page_id, slot

        nova = PaginaHeap.nova(self.pager)
        slot = nova.inserir(blob)
        self._marcar(nova)

        anteriores = list(self._cadeia())
        if anteriores:
            anterior = anteriores[-1]
            anterior.next_page = nova.page_id
            self._marcar(anterior)
        else:  # tabela sem pagina: a nova vira raiz
            self.meta["heap_root"] = nova.page_id
        return nova.page_id, slot

    def inserir(self, linha: Dict) -> int:
        self._cache_linhas.clear()
        # o rid e' a posicao fisica, entao o valor gravado no cabecalho da linha
        # e' so' informativo: quem manda e' (page_id, slot) de onde ela foi lida
        blob = self.codificador.codificar(dict(linha), 0)
        if len(blob) > self.pager.page_size - BASE - CABECALHO - SLOT:
            raise PaginaCheia(
                "registro de %d bytes nao cabe em uma pagina de %d"
                % (len(blob), self.pager.page_size)
            )
        page_id, slot = self._gravar(blob)
        return self.rid_de(page_id, slot)

    def localizar(self, rid: int) -> Optional[Tuple[PaginaHeap, int]]:
        page_id = rid >> 16
        slot = rid & 0xFFFF
        try:
            pagina = self._carregar(page_id)
        except (IndexError, ValueError):
            return None
        if pagina.ler(slot) is None:
            return None
        return pagina, slot

    def ler_rid(self, rid: int) -> Optional[Dict]:
        em_cache = self._cache_linhas.get(rid)
        if em_cache is not None:
            linha = dict(em_cache)
            linha["_rid"] = rid
            return linha
        achado = self.localizar(rid)
        if achado is None:
            return None
        pagina, slot = achado
        try:
            linha = self.codificador.decodificar(pagina.ler(slot))
        except (LinhaInvalida, ValueError, UnicodeDecodeError):
            return None
        if len(self._cache_linhas) < self._cache_max:
            self._cache_linhas[rid] = dict(linha)
        linha["_rid"] = rid
        return linha

    def atualizar(self, rid: int, linha: Dict) -> bool:
        self._cache_linhas.pop(rid, None)
        achado = self.localizar(rid)
        if achado is None:
            return False
        pagina, slot = achado
        pagina.remover(slot)
        blob = self.codificador.codificar(dict(linha), rid)
        try:
            novo_slot = pagina.inserir(blob)
        except PaginaCheia:
            self._marcar(pagina)
            page_id, novo_slot = self._gravar(blob)
            # o rid muda de endereco: quem chama (engine) atualiza o indice
            self.meta["ultimo_rid_movido"] = self.rid_de(page_id, novo_slot)
            return True
        self._marcar(pagina)
        # o slot muda mesmo quando a linha continua na mesma pagina
        self.meta["ultimo_rid_movido"] = self.rid_de(pagina.page_id, novo_slot)
        return True

    def remover(self, rid: int) -> bool:
        self._cache_linhas.pop(rid, None)
        achado = self.localizar(rid)
        if achado is None:
            return False
        pagina, slot = achado
        if not pagina.remover(slot):
            return False
        self._marcar(pagina)
        return True

    def contar(self) -> int:
        """Conta slots ocupados sem decodificar nenhuma linha."""
        total = 0
        for pagina in self._cadeia():
            for _slot, _blob in pagina.itens():
                total += 1
        return total
