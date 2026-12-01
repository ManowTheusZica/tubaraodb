"""Arvore B+ em disco: chaves de tamanho variavel, duplicatas e rebalanceamento.

Por que B+tree e nao hash: precisa de busca por faixa (WHERE id > 100), de
ordenacao sem sort externo e de varredura ordenada por prefixo - tres coisas que
hash nao faz. A mesma estrutura serve para a chave primaria e para indices
secundarios, inclusive em TEXT, porque quem compara e' o codec de bytes
(`chaves.py`), nao a arvore.

Layout de uma pagina de no (depois do CRC de 4 bytes):

    4      folha? (u8)      1 = folha, 0 = interno
    5      n_entradas (u16)
    7      ponteiro (u32)   folha: proxima folha | interno: filho mais a direita
    11     entradas

    folha:    klen u16 + chave + rid i64    (10 + klen bytes)
    interno:  klen u16 + chave + filho u32  (6 + klen bytes)

Chave duplicada e' permitida: a ordem e' (chave, rid), entao um indice
secundario com valor repetido continua unico o suficiente para achar o rid certo.
Busca por igualdade percorre as folhas encadeadas ate' o valor mudar.

Remocao faz borrow/merge de verdade: no' abaixo da ocupacao minima pega uma
entrada do irmao; se o irmao tambem esta no minimo, os dois viram um. Sem isso a
arvore continua correta, mas vira uma lista esparsa depois de muitos DELETEs -
e um indice que cresce para sempre e' bug de operacao, nao detalhe.
"""
from __future__ import annotations

import bisect
import struct
from typing import List, Optional, Tuple

from .pager import Pager, pagina_nova

BASE = 4            # crc
CABECALHO = 7       # folha + n_entradas + ponteiro
ENTRADA_FOLHA = 10  # klen(2) + rid(8)
ENTRADA_INTERNO = 6  # klen(2) + filho(4)


class No:
    __slots__ = ("page_id", "folha", "chaves", "valores", "filhos", "proximo")

    def __init__(self, page_id: int, folha: bool):
        self.page_id = page_id
        self.folha = folha
        self.chaves: List[bytes] = []
        self.valores: List[int] = []  # folha: rid
        self.filhos: List[int] = []   # interno: len = len(chaves) + 1
        self.proximo: int = 0         # folha: proxima | interno: filho a direita

    def __repr__(self) -> str:  # pragma: no cover - debug
        return "No(%d, folha=%s, n=%d)" % (self.page_id, self.folha, len(self.chaves))


def _tamanho_entrada(chave: bytes) -> int:
    return 2 + len(chave)


def _decodificar(pager: Pager, page_id: int, dados=None) -> No:
    if dados is None:
        dados = pager.ler(page_id)
    folha = dados[BASE] == 1
    n = struct.unpack_from("<H", dados, BASE + 1)[0]
    ponteiro = struct.unpack_from("<I", dados, BASE + 3)[0]
    no = No(page_id, folha)
    no.proximo = ponteiro
    posicao = BASE + CABECALHO
    for _ in range(n):
        tamanho = struct.unpack_from("<H", dados, posicao)[0]
        posicao += 2
        chave = bytes(dados[posicao : posicao + tamanho])
        posicao += tamanho
        if folha:
            rid = struct.unpack_from("<q", dados, posicao)[0]
            posicao += 8
            no.valores.append(rid)
        else:
            filho = struct.unpack_from("<I", dados, posicao)[0]
            posicao += 4
            no.filhos.append(filho)
        no.chaves.append(chave)
    if not folha:
        no.filhos.append(ponteiro)
    return no


def _codificar(pager: Pager, no: No) -> bytearray:
    dados = pagina_nova(pager.page_size)
    dados[BASE] = 1 if no.folha else 0
    struct.pack_into("<H", dados, BASE + 1, len(no.chaves))
    if no.folha:
        struct.pack_into("<I", dados, BASE + 3, no.proximo)
    else:
        struct.pack_into("<I", dados, BASE + 3, no.filhos[-1] if no.filhos else 0)

    posicao = BASE + CABECALHO
    for indice, chave in enumerate(no.chaves):
        struct.pack_into("<H", dados, posicao, len(chave))
        posicao += 2
        dados[posicao : posicao + len(chave)] = chave
        posicao += len(chave)
        if no.folha:
            struct.pack_into("<q", dados, posicao, no.valores[indice])
            posicao += 8
        else:
            struct.pack_into("<I", dados, posicao, no.filhos[indice])
            posicao += 4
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
        self._cache_nos = {}

    # ------------------------------------------------------------- utilidades

    def _ler(self, page_id: int) -> No:
        # sujos vem antes: o no' alterado nesta transacao ainda nao esta no arquivo
        if page_id in self.sujos:
            return _decodificar(self.pager, page_id, self.sujos[page_id])
        em_cache = self._cache_nos.get(page_id)
        if em_cache is not None:
            return em_cache
        no = _decodificar(self.pager, page_id)
        self._cache_nos[page_id] = no
        return no

    def _gravar(self, no: No) -> None:
        self.sujos[no.page_id] = _codificar(self.pager, no)
        self._cache_nos.clear()

    def _tamanho(self, no: No) -> int:
        """Tamanho serializado, calculado sem empacotar (empacotar estoura a pagina)."""
        total = BASE + CABECALHO
        extra = 8 if no.folha else 4
        for chave in no.chaves:
            total += 2 + len(chave) + extra
        return total

    def _cabe(self, no: No) -> bool:
        return self._tamanho(no) <= self.pager.page_size

    def _nova_folha(self) -> No:
        no = No(self.pager.alocar(), True)
        self._gravar(no)
        return no

    def _novo_interno(self) -> No:
        no = No(self.pager.alocar(), False)
        self._gravar(no)
        return no

    def _minimo(self, folha: bool) -> int:
        """Ocupacao minima para considerar o no' saudavel.

        Estimativa por entrada media: o objetivo e' evitar a lista esparsa, nao
        garantir fator de ocupacao exato como um B+tree de chave fixa.
        """
        livre = self.pager.page_size - BASE - CABECALHO
        return max(2, livre // 48)

    def _descer(self, chave: bytes, esquerda: bool = False) -> Tuple[List[Tuple[No, int]], No]:
        """Desce ate a folha devolvendo o caminho [(no_interno, indice_filho)].

        `esquerda=True` usa bisect_left: com chave repetida, o separador igual a
        chave manda para a subarvore da esquerda, que e' onde a primeira
        ocorrencia mora. Insercao usa bisect_right (a direita).
        """
        caminho: List[Tuple[No, int]] = []
        page_id = self.raiz
        while True:
            no = self._ler(page_id)
            if no.folha:
                return caminho, no
            indice = (
                bisect.bisect_left(no.chaves, chave)
                if esquerda
                else bisect.bisect_right(no.chaves, chave)
            )
            caminho.append((no, indice))
            page_id = no.filhos[indice]

    # ----------------------------------------------------------------- busca

    def buscar(self, chave: bytes) -> Optional[int]:
        _caminho, folha = self._descer(chave)
        indice = bisect.bisect_left(folha.chaves, chave)
        if indice < len(folha.chaves) and folha.chaves[indice] == chave:
            return folha.valores[indice]
        return None

    def buscar_todos(self, prefixo: bytes) -> List[int]:
        """Rids de todas as chaves que comecam com o prefixo.

        O rid vai no fim da chave, entao o prefixo identifica o valor do indice
        e o desempate fica no sufixo. Usado no indice secundario.
        """
        inicio = prefixo + b"\x00" * 8
        fim = prefixo + b"\xff" * 8
        return [rid for _chave, rid in self.faixa(inicio, fim)]

    def faixa(self, inicio: Optional[bytes], fim: Optional[bytes]) -> List[Tuple[bytes, int]]:
        """Pares (chave, rid) com inicio <= chave <= fim, em ordem. None = aberto."""
        chave_inicial = inicio if inicio is not None else b""
        _caminho, folha = self._descer(chave_inicial, esquerda=True)
        resultado: List[Tuple[bytes, int]] = []
        while True:
            for indice, chave in enumerate(folha.chaves):
                if inicio is not None and chave < inicio:
                    continue
                if fim is not None and chave > fim:
                    return resultado
                resultado.append((chave, folha.valores[indice]))
            if not folha.proximo:
                return resultado
            folha = self._ler(folha.proximo)

    def todos(self) -> List[Tuple[bytes, int]]:
        return self.faixa(None, None)

    # ------------------------------------------------------------- insercao

    def inserir(self, chave: bytes, valor: int) -> bool:
        """Insere (chave, valor). Chave ja existente devolve False.

        A unicidade e' da chave fisica: quem precisa de valor repetido compoe
        `valor + rid` antes de chamar (ver `chaves.compor`).
        """
        caminho, folha = self._descer(chave)
        posicao = bisect.bisect_left(folha.chaves, chave)
        if posicao < len(folha.chaves) and folha.chaves[posicao] == chave:
            return False

        folha.chaves.insert(posicao, chave)
        folha.valores.insert(posicao, valor)

        if self._cabe(folha):
            self._gravar(folha)
            return True

        if _tamanho_entrada(chave) + BASE + CABECALHO > self.pager.page_size:
            raise ValueError("chave maior que a pagina (%d bytes)" % len(chave))

        # split unico: metade fica, metade vai para a nova folha
        metade = max(1, len(folha.chaves) // 2)
        nova = self._nova_folha()
        nova.chaves = folha.chaves[metade:]
        nova.valores = folha.valores[metade:]
        nova.proximo = folha.proximo
        folha.chaves = folha.chaves[:metade]
        folha.valores = folha.valores[:metade]
        folha.proximo = nova.page_id
        self._gravar(folha)
        self._gravar(nova)
        self._propagar(caminho, nova.chaves[0], nova.page_id)
        return True

    def _propagar(self, caminho, chave_separadora: bytes, novo_filho: int) -> None:
        while caminho:
            pai, indice = caminho.pop()
            pai.chaves.insert(indice, chave_separadora)
            pai.filhos.insert(indice + 1, novo_filho)
            if self._cabe(pai):
                self._gravar(pai)
                return

            metade = max(1, len(pai.chaves) // 2)
            sobe = pai.chaves[metade]
            irmao = self._novo_interno()
            irmao.chaves = pai.chaves[metade + 1 :]
            irmao.filhos = pai.filhos[metade + 1 :]
            pai.chaves = pai.chaves[:metade]
            pai.filhos = pai.filhos[: metade + 1]
            self._gravar(pai)
            self._gravar(irmao)
            chave_separadora = sobe
            novo_filho = irmao.page_id

        # a raiz estourou: nova raiz com um separador
        novo = self._ler(self.raiz)
        nova_raiz = self._novo_interno()
        nova_raiz.chaves = [chave_separadora]
        nova_raiz.filhos = [novo.page_id, novo_filho]
        self._gravar(nova_raiz)
        self.raiz = nova_raiz.page_id

    # -------------------------------------------------------------- remocao

    def remover(self, chave: bytes, valor: Optional[int] = None) -> bool:
        """Remove a chave exata. `valor` existe so' por compatibilidade de API."""
        caminho, folha = self._descer(chave)
        posicao = bisect.bisect_left(folha.chaves, chave)
        if posicao >= len(folha.chaves) or folha.chaves[posicao] != chave:
            return False
        alvo = posicao

        del folha.chaves[alvo]
        del folha.valores[alvo]
        self._gravar(folha)

        if not caminho:
            return True  # raiz: pode ficar vazia

        if len(folha.chaves) >= self._minimo(True):
            self._reparar_separadores(caminho, folha)
            return True

        self._rebalancear(caminho, folha, folha=True)
        return True

    def _recalcular(self, pai: No, de: int) -> None:
        """Reconstroi os separadores do pai a partir dos filhos reais.

        Depois de borrow/merge, o primeiro par do irmao tambem muda - nao so' do
        no' alterado. Recalcular do indice afetado para a direita e' mais barato
        que tentar adivinhar qual separador ficou velho.
        """
        for indice in range(max(1, de), len(pai.filhos)):
            filho = self._ler(pai.filhos[indice])
            if filho.chaves and indice - 1 < len(pai.chaves):
                pai.chaves[indice - 1] = filho.chaves[0]
        self._gravar(pai)

    def _reparar_separadores(self, caminho, no: No) -> None:
        filho = no
        while caminho:
            pai, indice = caminho.pop()
            if indice > 0 and filho.chaves:
                if pai.chaves[indice - 1] != filho.chaves[0]:
                    pai.chaves[indice - 1] = filho.chaves[0]
                    self._gravar(pai)
            filho = pai

    def _rebalancear(self, caminho, no: No, folha: bool) -> None:
        """Borrow do irmao; se nao der, merge. Sobe enquanto o pai underflowar."""
        while caminho:
            pai, indice = caminho.pop()
            esquerda = pai.filhos[indice - 1] if indice > 0 else None
            direita = pai.filhos[indice + 1] if indice + 1 < len(pai.filhos) else None

            irmao_id = esquerda if esquerda is not None else direita
            if irmao_id is None:
                return
            irmao = self._ler(irmao_id)
            irmao_dir = irmao_id == direita
            minimo = self._minimo(folha)

            if len(irmao.chaves) > minimo:
                # borrow: uma entrada muda de lado
                if folha:
                    if irmao_dir:
                        chave = irmao.chaves.pop(0)
                        valor = irmao.valores.pop(0)
                        no.chaves.append(chave)
                        no.valores.append(valor)
                    else:
                        chave = irmao.chaves.pop()
                        valor = irmao.valores.pop()
                        no.chaves.insert(0, chave)
                        no.valores.insert(0, valor)
                else:
                    if irmao_dir:
                        no.chaves.append(pai.chaves[indice])
                        no.filhos.append(irmao.filhos.pop(0))
                        pai.chaves[indice] = irmao.chaves.pop(0)
                    else:
                        no.chaves.insert(0, pai.chaves[indice - 1])
                        no.filhos.insert(0, irmao.filhos.pop())
                        pai.chaves[indice - 1] = irmao.chaves.pop()
                self._gravar(no)
                self._gravar(irmao)
                self._recalcular(pai, min(indice, indice - 1 if not irmao_dir else indice))
                self._reparar_separadores(caminho, pai)
                return

            # merge: tenta juntar os dois; se nao couber, redistribui
            if irmao_dir:
                primeiro, segundo = no, irmao
                separador = indice
            else:
                primeiro, segundo = irmao, no
                separador = indice - 1

            if folha:
                chaves = primeiro.chaves + segundo.chaves
                valores = primeiro.valores + segundo.valores
                proximo = segundo.proximo
            else:
                chaves = primeiro.chaves + [pai.chaves[separador]] + segundo.chaves
                valores = primeiro.filhos + segundo.filhos
                proximo = valores[-1] if valores else primeiro.proximo

            juntos = No(primeiro.page_id, folha)
            juntos.chaves = chaves
            juntos.valores = valores
            juntos.filhos = valores if not folha else []
            juntos.proximo = proximo

            if self._cabe(juntos):
                if folha:
                    primeiro.chaves, primeiro.valores = chaves, valores
                    primeiro.proximo = proximo
                else:
                    primeiro.chaves = chaves
                    primeiro.filhos = valores
                    primeiro.proximo = proximo
                self._gravar(primeiro)
                self.sujos.pop(segundo.page_id, None)
                del pai.chaves[separador]
                del pai.filhos[separador + 1]
                self._recalcular(pai, separador)
                self._reparar_separadores(caminho, pai)
            else:
                # nao cabe junto: divide no meio e atualiza o separador
                metade = max(1, len(chaves) // 2)
                if folha:
                    primeiro.chaves = chaves[:metade]
                    primeiro.valores = valores[:metade]
                    primeiro.proximo = segundo.page_id
                    segundo.chaves = chaves[metade:]
                    segundo.valores = valores[metade:]
                    segundo.proximo = proximo
                else:
                    primeiro.chaves = chaves[:metade]
                    primeiro.filhos = valores[: metade + 1]
                    segundo.chaves = chaves[metade + 1 :]
                    segundo.filhos = valores[metade + 1 :]
                    segundo.proximo = proximo
                self._gravar(primeiro)
                self._gravar(segundo)
                pai.chaves[separador] = segundo.chaves[0] if segundo.chaves else pai.chaves[separador]
                self._gravar(pai)
                self._reparar_separadores(caminho, primeiro)
                return

            self._gravar(pai)

            if not pai.filhos:
                return
            if pai.page_id == self.raiz:
                # raiz com um filho so': encolhe a altura
                if len(pai.chaves) == 0 and len(pai.filhos) == 1:
                    self.raiz = pai.filhos[0]
                    self.sujos.pop(pai.page_id, None)
                return
            if len(pai.chaves) >= self._minimo(False):
                self._reparar_separadores(caminho, pai)
                return
            no = pai
            folha = False
        return

    # ------------------------------------------------------------------ info

    def paginas(self) -> List[int]:
        """Todas as paginas da arvore (para free list no DROP INDEX)."""
        vistas = []
        pilha = [self.raiz]
        visitadas = set()
        while pilha:
            page_id = pilha.pop()
            if page_id in visitadas:
                continue
            visitadas.add(page_id)
            vistas.append(page_id)
            no = self._ler(page_id)
            if not no.folha:
                pilha.extend(no.filhos)
        return vistas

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
