"""Catalogo: o que existe no banco (tabelas, colunas, rowid corrente).

Fica inteiro em uma pagina (JSON). 4 KB dao para centenas de tabelas, o que e'
folgado para um banco pessoal e evita uma tabela de sistema com o mesmo problema
que ela resolveria. Quando passar disso, o catalogo vira heap como qualquer outra
tabela - anotado no README como limite conhecido.
"""
from __future__ import annotations

import json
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


class CatalogError(Exception):
    pass


class Catalogo:
    def __init__(self, pager: Pager):
        self.pager = pager
        self.sujo = False
        self.dados = self._carregar()

    def _carregar(self) -> Dict:
        try:
            bruto = pager_leitura(self.pager)
        except IndexError:
            return json.loads(json.dumps(VAZIO))
        if not bruto.strip(b"\x00"):
            return json.loads(json.dumps(VAZIO))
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
        pagina_nova_bytes = pagina_nova(self.pager.page_size)
        self.pager.escrever(raiz, pagina_nova_bytes)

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

    def bytes_pagina(self) -> bytearray:
        bruto = json.dumps(self.dados, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(bruto) > PAGE_SIZE - 4:
            raise CatalogError(
                "catalogo nao cabe em uma pagina (%d bytes); divida em menos tabelas"
                % len(bruto)
            )
        dados = bytearray(self.pager.page_size)
        dados[4 : 4 + len(bruto)] = bruto
        return dados


def pager_leitura(pager: Pager) -> bytes:
    dados = pager.ler(PAGINA_CATALOGO)
    return bytes(dados[4:])
