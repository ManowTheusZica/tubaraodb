"""Arvore B+ em disco: folhas encadeadas + internos com separadores.

Por que B+tree e nao hash: precisa de busca por faixa (WHERE id > 100) e de
ordenacao sem sort externo. Hash resolve igualdade e nada mais.

Layout de uma pagina de no (depois do CRC de 4 bytes):

    4      folha? (u8)      1 = folha, 0 = interno
    5      n_chaves (u16)
    7      ponteiro (u32)   folha: proxima folha | interno: filho mais a direita
    11     entradas

    folha:    chave i64 + rid i64      (16 bytes cada)
    interno:  chave i64 + filho u32    (12 bytes cada) + filho a direita

Chaves unicas (a PK). Sem rebalanceamento na remocao em v0.1: a folha pode ficar
vazia, o que desperdica pagina mas nunca corrompe. Merge/borrow e' otimizacao,
nao correcao - anotado no README.

Decodificar a pagina inteira para listas e reescrever custa microssegundos por
no' e deixa o codigo auditavel; mmap com patches no lugar seria mais rapido e
muito mais facil de errar por 1 byte.
"""
from __future__ import annotations

import bisect
import struct
from typing import List, Optional, Tuple

from .pager import Pager, pagina_nova

BASE = 4  # crc
CABECALHO = 7
FORMATO_ENTRADA_FOLHA = "<qq"
TAM_ENTRADA_FOLHA = 16
FORMATO_ENTRADA_INTERNO = "<qi"
TAM_ENTRADA_INTERNO = 12


class No:
    __slots__ = ("page_id", "folha", "chaves", "valores", "filhos", "proximo")

    def __init__(self, page_id: int, folha: bool):
        self.page_id = page_id
        self.folha = folha
        self.chaves: List[int] = []
        self.valores: List[int] = []  # folha: rids
        self.filhos: List[int] = []  # interno: len = len(chaves) + 1
        self.proximo: int = 0  # folha: proxima folha | interno: filho a direita


def _capacidade(page_size: int, folha: bool) -> int:
    livre = page_size - BASE - CABECALHO
    if folha:
        return livre // TAM_ENTRADA_FOLHA
    return (livre - 4) // TAM_ENTRADA_INTERNO


def _decodificar(pager: Pager, page_id: int, dados=None) -> No:
    if dados is None:
        dados = pager.ler(page_id)
    folha = dados[BASE] == 1
    n_chaves = struct.unpack_from("<H", dados, BASE + 1)[0]
    ponteiro = struct.unpack_from("<I", dados, BASE + 3)[0]
    no = No(page_id, folha)
    no.proximo = ponteiro
    posicao = BASE + CABECALHO
    if folha:
        no.chaves = []
        no.valores = []
        for _ in range(n_chaves):
            chave, valor = struct.unpack_from(FORMATO_ENTRADA_FOLHA, dados, posicao)
            no.chaves.append(chave)
            no.valores.append(valor)
            posicao += TAM_ENTRADA_FOLHA
    else:
        no.chaves = []
        no.filhos = []
        for _ in range(n_chaves):
            chave, filho = struct.unpack_from(FORMATO_ENTRADA_INTERNO, dados, posicao)
            no.chaves.append(chave)
            no.filhos.append(filho)
            posicao += TAM_ENTRADA_INTERNO
        no.filhos.append(ponteiro)
    return no


def _codificar(pager: Pager, no: No) -> bytearray:
    dados = pagina_nova(pager.page_size)
    dados[BASE] = 1 if no.folha else 0
    struct.pack_into("<H", dados, BASE + 1, len(no.chaves))
    if no.folha:
        struct.pack_into("<I", dados, BASE + 3, no.proximo)
        posicao = BASE + CABECALHO
        for chave, valor in zip(no.chaves, no.valores):
            struct.pack_into(FORMATO_ENTRADA_FOLHA, dados, posicao, chave, valor)
            posicao += TAM_ENTRADA_FOLHA
    else:
        ponteiro = no.filhos[-1] if no.filhos else 0
        struct.pack_into("<I", dados, BASE + 3, ponteiro)
        posicao = BASE + CABECALHO
        for chave, filho in zip(no.chaves, no.filhos[:-1]):
            struct.pack_into(FORMATO_ENTRADA_INTERNO, dados, posicao, chave, filho)
            posicao += TAM_ENTRADA_INTERNO
    return dados


class ArvoreB:
    @classmethod
    def criar(cls, pager: Pager, sujos: Optional[dict] = None):
        """Aloca uma raiz folha vazia e devolve (arvore, page_id)."""
        sujos = sujos if sujos is not None else {}
        page_id = pager.alocar()
        no = No(page_id, True)
        sujos[page_id] = _codificar(pager, no)
        return cls(pager, page_id, sujos), page_id

    def __init__(self, pager: Pager, raiz: int, sujos: Optional[dict] = None):
        self.pager = pager
        self.raiz = raiz
        self.sujos = sujos if sujos is not None else {}

    # ------------------------------------------------------------- utilidades

    def _ler(self, page_id: int) -> No:
        # sujos vem antes: o no' alterado nesta transacao ainda nao esta no arquivo
        return _decodificar(self.pager, page_id, self.sujos.get(page_id))

    def _gravar(self, no: No) -> None:
        self.sujos[no.page_id] = _codificar(self.pager, no)

    def _nova_folha(self) -> No:
        page_id = self.pager.alocar()
        no = No(page_id, True)
        self._gravar(no)
        return no

    def _novo_interno(self) -> No:
        page_id = self.pager.alocar()
        no = No(page_id, False)
        self._gravar(no)
        return no

    def _descer(self, chave: int) -> Tuple[List[Tuple[No, int]], No]:
        """Desce ate a folha devolvendo o caminho [(no_interno, indice_filho)]."""
        caminho: List[Tuple[No, int]] = []
        page_id = self.raiz
        while True:
            no = self._ler(page_id)
            if no.folha:
                return caminho, no
            # bisect_right: chave igual a um separador mora na subarvore da direita
            indice = bisect.bisect_right(no.chaves, chave)
            caminho.append((no, indice))
            page_id = no.filhos[indice]

    # ----------------------------------------------------------------- busca

    def buscar(self, chave: int) -> Optional[int]:
        _caminho, folha = self._descer(chave)
        indice = bisect.bisect_left(folha.chaves, chave)
        if indice < len(folha.chaves) and folha.chaves[indice] == chave:
            return folha.valores[indice]
        return None

    def faixa(self, inicio: int, fim: int) -> List[Tuple[int, int]]:
        """Pares (chave, rid) com inicio <= chave <= fim, em ordem."""
        if fim < inicio:
            return []
        _caminho, folha = self._descer(inicio)
        resultado: List[Tuple[int, int]] = []
        while True:
            for chave, valor in zip(folha.chaves, folha.valores):
                if chave < inicio:
                    continue
                if chave > fim:
                    return resultado
                resultado.append((chave, valor))
            if not folha.proximo:
                return resultado
            folha = self._ler(folha.proximo)

    def todos(self) -> List[Tuple[int, int]]:
        if self.buscar_tudo_vazio():
            return []
        _caminho, folha = self._descer(-(2**63))
        while not folha.chaves and folha.proximo:
            folha = self._ler(folha.proximo)
        resultado: List[Tuple[int, int]] = []
        while True:
            resultado.extend(zip(folha.chaves, folha.valores))
            if not folha.proximo:
                return resultado
            folha = self._ler(folha.proximo)

    def buscar_tudo_vazio(self) -> bool:
        raiz = self._ler(self.raiz)
        return raiz.folha and not raiz.chaves

    # ------------------------------------------------------------- insercao

    def inserir(self, chave: int, valor: int) -> bool:
        """Insere (chave, valor). Chave duplicada: False, sem alterar nada."""
        caminho, folha = self._descer(chave)
        indice = bisect.bisect_left(folha.chaves, chave)
        if indice < len(folha.chaves) and folha.chaves[indice] == chave:
            return False

        folha.chaves.insert(indice, chave)
        folha.valores.insert(indice, valor)
        if len(folha.chaves) <= _capacidade(self.pager.page_size, True):
            self._gravar(folha)
            return True

        # split: metade fica, metade vai para a nova folha
        meio = len(folha.chaves) // 2
        nova = No(self.pager.alocar(), True)
        nova.chaves = folha.chaves[meio:]
        nova.valores = folha.valores[meio:]
        nova.proximo = folha.proximo
        folha.chaves = folha.chaves[:meio]
        folha.valores = folha.valores[:meio]
        folha.proximo = nova.page_id

        self._gravar(folha)
        self._gravar(nova)
        self._propagar(caminho, nova.chaves[0], nova.page_id)
        return True

    def _propagar(self, caminho, chave_separadora: int, novo_filho: int) -> None:
        while caminho:
            pai, indice = caminho.pop()
            pai.chaves.insert(indice, chave_separadora)
            pai.filhos.insert(indice + 1, novo_filho)
            if len(pai.chaves) <= _capacidade(self.pager.page_size, False):
                self._gravar(pai)
                return

            meio = len(pai.chaves) // 2
            sobe = pai.chaves[meio]
            irmao = No(self.pager.alocar(), False)
            irmao.chaves = pai.chaves[meio + 1 :]
            irmao.filhos = pai.filhos[meio + 1 :]
            pai.chaves = pai.chaves[:meio]
            pai.filhos = pai.filhos[: meio + 1]
            self._gravar(pai)
            self._gravar(irmao)
            chave_separadora = sobe
            novo_filho = irmao.page_id

        # a raiz estourou: nova raiz com um separador
        nova_raiz = self._novo_interno()
        novo = self._ler(self.raiz)
        nova_raiz.chaves = [chave_separadora]
        nova_raiz.filhos = [novo.page_id, novo_filho]
        self._gravar(nova_raiz)
        self.raiz = nova_raiz.page_id

    # -------------------------------------------------------------- remocao

    def remover(self, chave: int) -> bool:
        caminho, folha = self._descer(chave)
        indice = bisect.bisect_left(folha.chaves, chave)
        if indice >= len(folha.chaves) or folha.chaves[indice] != chave:
            return False
        del folha.chaves[indice]
        del folha.valores[indice]
        self._gravar(folha)

        # v0.1: sem merge/borrow. Se o separador era a chave removida, ajusta o pai.
        if folha.chaves:
            self._ajustar_separador(caminho, folha.chaves[0])
        return True

    def _ajustar_separador(self, caminho, novo_separador: int) -> None:
        if not caminho:
            return
        pai, indice = caminho[-1]
        if indice > 0 and pai.chaves[indice - 1] < novo_separador:
            return
        if indice > 0:
            pai.chaves[indice - 1] = novo_separador
            self._gravar(pai)

    # ------------------------------------------------------------------ info

    def altura(self) -> int:
        altura = 1
        page_id = self.raiz
        while True:
            no = self._ler(page_id)
            if no.folha:
                return altura
            altura += 1
            page_id = no.filhos[0]

    def contar_entradas(self) -> int:
        return len(self.todos())
