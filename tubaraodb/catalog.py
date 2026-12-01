"""Catalogo: o que existe no banco (tabelas, colunas, indices, rowid corrente).

O catalogo e' um JSON encadeado em varias paginas. A pagina 1 guarda o primeiro
pedaco; o cabecalho de cada pagina tem o id da proxima (0 = fim) e o tamanho do
pedaco. Banco antigo, com o JSON inteiro na pagina 1, continua sendo lido: se o
conteudo comeca com '{', o formato e' legado e nao existe encadeamento.
"""
from __future__ import annotations

import json
import struct
from typing import Dict, List, Optional

from .pager import PAGINA_CATALOGO, PAGE_SIZE, Pager, pagina_nova

TIPOS = ("INT", "INTEGER", "TEXT", "REAL", "FLOAT", "BOOL", "BOOLEAN")

TIPOS_NORMALIZADOS = {
    "INT": "INT",
    "INTEGER": "INT",
    "TEXT": "TEXT",
    "REAL": "REAL",
    "FLOAT": "REAL",
    "BOOL": "BOOL",
    "BOOLEAN": "BOOL",
}

VAZIO = {"next_table": 2, "tabelas": {}}

CABECALHO_CHUNK = 6  # u32 proxima pagina + u16 tamanho do pedaco
CAPACIDADE = PAGE_SIZE - 4 - CABECALHO_CHUNK


class CatalogError(Exception):
    pass


class Catalogo:
    def __init__(self, pager: Pager):
        self.pager = pager
        self.sujo = False
        self.paginas_extras: List[int] = []
        self.dados = self._carregar()

    # ------------------------------------------------------------------ leitura

    def _carregar(self) -> Dict:
        try:
            bruto = pager_leitura(self.pager)
        except IndexError:
            return json.loads(json.dumps(VAZIO))
        if not bruto.strip(b"\x00"):
            return json.loads(json.dumps(VAZIO))
        if bruto[:1] == b"{":
            return self._decodificar(bruto)  # formato legado: uma pagina so'

        pedacos = []
        page_id = PAGINA_CATALOGO
        vistos = set()
        while page_id:
            if page_id in vistos:  # pragma: no cover - arquivo corrompido
                break
            vistos.add(page_id)
            dados = self.pager.ler(page_id)
            proxima, tamanho = struct.unpack_from("<IH", dados, 4)
            pedacos.append(bytes(dados[4 + CABECALHO_CHUNK : 4 + CABECALHO_CHUNK + tamanho]))
            if page_id != PAGINA_CATALOGO:
                self.paginas_extras.append(page_id)
            page_id = proxima
        return self._decodificar(b"".join(pedacos))

    def _decodificar(self, bruto: bytes) -> Dict:
        try:
            dados = json.loads(bruto.decode("utf-8").rstrip("\x00"))
        except (ValueError, UnicodeDecodeError):
            return json.loads(json.dumps(VAZIO))
        dados.setdefault("tabelas", {})
        dados.setdefault("next_table", 2)
        return dados

    # ------------------------------------------------------------------ escrita

    def criar_tabela(self, nome: str, colunas: List[Dict], pk: Optional[str]) -> Dict:
        nome = nome.lower()
        if nome in self.dados["tabelas"]:
            raise CatalogError("tabela '%s' ja' existe" % nome)
        if not colunas:
            raise CatalogError("tabela precisa de pelo menos uma coluna")
        vistos = set()
        for coluna in colunas:
            chave = coluna["nome"].lower()
            if chave in vistos:
                raise CatalogError("coluna duplicada: %s" % chave)
            vistos.add(chave)

        raiz = self.pager.alocar()
        self.pager.escrever(raiz, pagina_nova(self.pager.page_size))

        meta = {
            "nome": nome,
            "heap_root": raiz,
            "last_page": raiz,
            "next_rid": 1,
            "colunas": colunas,
            "pk": pk.lower() if pk else None,
            "indices": [],
        }
        self.dados["tabelas"][nome] = meta
        self.dados["next_table"] = int(self.dados.get("next_table", 2)) + 1
        self.sujo = True
        return meta

    def remover_tabela(self, nome: str) -> bool:
        nome = nome.lower()
        meta = self.dados["tabelas"].pop(nome, None)
        if meta is None:
            return False
        self.sujo = True
        return True

    def tabela(self, nome: str) -> Optional[Dict]:
        return self.dados["tabelas"].get(nome.lower())

    def tabelas(self) -> List[str]:
        return sorted(self.dados["tabelas"])

    def marcar_sujo(self) -> None:
        self.sujo = True

    # --------------------------------------------------------------- paginacao

    def bytes_pagina(self) -> bytearray:
        """Compatibilidade: devolve a primeira pagina do JSON encadeado."""
        return self.paginas()[PAGINA_CATALOGO]

    def paginas(self) -> Dict[int, bytearray]:
        bruto = json.dumps(self.dados, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        pedacos = [bruto[i : i + CAPACIDADE] for i in range(0, len(bruto), CAPACIDADE)] or [b""]
        ids = [PAGINA_CATALOGO] + list(self.paginas_extras)
        while len(ids) < len(pedacos):
            ids.append(self.pager.alocar())
            self.paginas_extras.append(ids[-1])
        saida: Dict[int, bytearray] = {}
        for indice, pedaco in enumerate(pedacos):
            proxima = ids[indice + 1] if indice + 1 < len(pedacos) else 0
            dados = bytearray(self.pager.page_size)
            struct.pack_into("<IH", dados, 4, proxima, len(pedaco))
            dados[4 + CABECALHO_CHUNK : 4 + CABECALHO_CHUNK + len(pedaco)] = pedaco
            saida[ids[indice]] = dados
        for page_id in ids[len(pedacos) :]:
            dados = bytearray(self.pager.page_size)
            struct.pack_into("<IH", dados, 4, 0, 0)
            saida[page_id] = dados
        return saida


def pager_leitura(pager: Pager) -> bytes:
    dados = pager.ler(PAGINA_CATALOGO)
    return bytes(dados[4:])
