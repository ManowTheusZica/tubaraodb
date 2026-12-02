"""Executor SQL: parser AST -> heap + indices + WAL.

Camadas e por que cada uma existe:

    heaps        linhas em slotted pages (heap.py)
    indices      B+tree em disco, um por coluna indexada (btree.py)
    transacao    BEGIN/COMMIT/ROLLBACK com imagem anterior das paginas
    WAL          o commit so' vale depois do fsync do log (wal.py)

Regras que o codigo respeita:

1. Nenhum indice e' fonte da verdade. Se o indice sumir, `REINDEX` reconstroi
   varrendo o heap. Indice e' acelerador, nao armazenamento.
2. Antes de qualquer escrita, a imagem original da pagina e' guardada. E' isso
   que permite ROLLBACK sem journal de undo separado.
3. Predicado so' vira busca de indice quando a comparacao e' coluna contra
   literal - comparar duas colunas exige varredura, e fingir o contrario daria
   resultado errado.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
import struct
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .btree import ArvoreB
from .catalog import Catalogo, CatalogError
from .chaves import codificar
from .heap import PaginaCheia, Tabela
from .pager import (
    PAGINA_CABECALHO,
    PAGINA_CATALOGO,
    PageCorrompida,
    Pager,
)
from .parser import ErroSintaxe, dividir_comandos, parse
from .rowcodec import CodificadorBinario
from .version import __version__
from .wal import WAL

TIPOS_NORMALIZADOS = {
    "INT": "INT",
    "INTEGER": "INT",
    "TEXT": "TEXT",
    "VARCHAR": "TEXT",
    "REAL": "REAL",
    "FLOAT": "REAL",
    "BOOL": "BOOL",
    "BOOLEAN": "BOOL",
}

_abertos: Dict[str, int] = {}
_guarda_abertos = threading.Lock()


class ErroSQL(Exception):
    pass


class Resultado:
    def __init__(
        self,
        colunas: Optional[List[str]] = None,
        linhas: Optional[List[Dict[str, Any]]] = None,
        afetadas: int = 0,
        duracao_ms: float = 0.0,
        mensagem: str = "",
    ):
        self.colunas = colunas or []
        self.linhas = linhas or []
        self.afetadas = afetadas
        self.duracao_ms = duracao_ms
        self.mensagem = mensagem

    def para_dict(self) -> Dict[str, Any]:
        return {
            "columns": self.colunas,
            "rows": self.linhas,
            "rows_affected": self.afetadas,
            "ms": round(self.duracao_ms, 3),
            "message": self.mensagem,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug
        return "Resultado(%d linhas, %d afetadas)" % (len(self.linhas), self.afetadas)


# ------------------------------------------------------------------ conversoes


def _como_int(valor: Any, coluna: str) -> int:
    if isinstance(valor, bool):
        raise ErroSQL("coluna %s e' INT e recebeu BOOL" % coluna)
    if isinstance(valor, int):
        return valor
    if isinstance(valor, float) and valor.is_integer():
        return int(valor)
    if isinstance(valor, str):
        try:
            return int(valor.strip())
        except ValueError:
            pass
    raise ErroSQL("coluna %s espera INT, recebeu %r" % (coluna, valor))


def _como_real(valor: Any, coluna: str) -> float:
    if isinstance(valor, bool):
        raise ErroSQL("coluna %s e' REAL e recebeu BOOL" % coluna)
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, str):
        texto = valor.strip().replace(",", ".")
        try:
            return float(texto)
        except ValueError:
            pass
    raise ErroSQL("coluna %s espera REAL, recebeu %r" % (coluna, valor))


def _como_bool(valor: Any, coluna: str) -> bool:
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, int) and valor in (0, 1):
        return bool(valor)
    if isinstance(valor, str):
        texto = valor.strip().lower()
        if texto in ("true", "1", "sim", "s"):
            return True
        if texto in ("false", "0", "nao", "não", "n"):
            return False
    raise ErroSQL("coluna %s espera BOOL, recebeu %r" % (coluna, valor))


def _como_texto(valor: Any, coluna: str) -> str:
    if isinstance(valor, bool):
        return "true" if valor else "false"
    return str(valor)


CONVERSORES = {
    "INT": _como_int,
    "REAL": _como_real,
    "BOOL": _como_bool,
    "TEXT": _como_texto,
}


@lru_cache(maxsize=256)
def _padrao_like(padrao: str) -> "re.Pattern":
    partes = []
    for caractere in padrao:
        if caractere == "%":
            partes.append(".*")
        elif caractere == "_":
            partes.append(".")
        else:
            partes.append(re.escape(caractere))
    # IGNORECASE: LIKE do TubaraoDB nao diferencia maiuscula de minuscula
    return re.compile("^" + "".join(partes) + "$", re.DOTALL | re.IGNORECASE)


def _prefixo_like(padrao: str) -> Optional[str]:
    """Prefixo literal de um LIKE 'texto%' - o unico caso que o indice resolve."""
    if not isinstance(padrao, str):
        return None
    if "%" not in padrao and "_" not in padrao:
        return padrao
    if padrao.endswith("%") and "%" not in padrao[:-1] and "_" not in padrao:
        return padrao[:-1]
    return None


class Database:
    def __init__(
        self,
        caminho,
        sincronizar: bool = True,
        travar: bool = True,
        somente_leitura: bool = False,
    ):
        self.somente_leitura = bool(somente_leitura)
        self.caminho = Path(caminho)
        chave = str(self.caminho.resolve())
        with _guarda_abertos:
            _abertos[chave] = _abertos.get(chave, 0) + 1
        self._chave_aberto = chave
        self._trava_processo = None
        self._tem_trava = True

        self.pager = Pager(self.caminho)
        if travar:
            self._trava_processo = self._travar_arquivo(compartilhada=self.somente_leitura)
            self._tem_trava = True

        self.wal = WAL(str(self.caminho) + "-wal", self.pager.page_size, sincronizar)
        self.paginas_recuperadas = self.wal.recuperar(self.pager)
        self.catalogo = Catalogo(self.pager)
        self.sujos: Dict[int, bytearray] = {}
        self._arvores: Dict[Any, "ArvoreB"] = {}
        self._ast_cache: Dict[str, Dict] = {}
        self._tabelas: Dict[str, Tabela] = {}

        self._trava = threading.RLock()
        self.em_transacao = False
        self.em_snapshot = False
        self._antes: Dict[int, bytes] = {}
        self._n_paginas_antes = 0
        self._alteracoes_pendentes = 0

        self.pager.ao_alocar = self._guardar_alocacao

    # ------------------------------------------------------------------ lock

    def _soltar_trava(self) -> None:
        """Snapshot nao segura trava: o retrato e' consistente pelo LSN."""
        if self._trava_processo is None:
            return
        self._tem_trava = False
        try:
            self._trava_processo.flock(self.pager.arquivo.fileno(), self._trava_processo.LOCK_UN)
        except OSError:  # pragma: no cover
            pass

    def _reelevar_trava(self) -> None:
        if self._trava_processo is None:
            return
        for _tentativa in range(40):
            try:
                self._trava_processo.flock(
                    self.pager.arquivo.fileno(),
                    self._trava_processo.LOCK_EX | self._trava_processo.LOCK_NB,
                )
                self._tem_trava = True
                return
            except OSError:
                time.sleep(0.05)
        raise ErroSQL("nao da para sair do snapshot: banco em uso (%s)" % self.caminho)

    def _travar_arquivo(self, compartilhada: bool = False):
        """Trava de processo (advisory, flock).

        Escritor pega LOCK_EX (um por arquivo); leitor pega LOCK_SH, entao varios
        leitores convivem entre si e com o escritor entre commits. Nao e' MVCC:
        o leitor ve o estado do ultimo commit, nao um retrato do inicio da query.
        """
        try:
            import fcntl
        except ImportError:  # pragma: no cover - Windows
            return None
        try:
            modo = fcntl.LOCK_SH if compartilhada else fcntl.LOCK_EX
            fcntl.flock(self.pager.arquivo.fileno(), modo | fcntl.LOCK_NB)
            return fcntl
        except OSError:
            raise ErroSQL("banco em uso por outro processo: %s" % self.caminho)

    # -------------------------------------------------------------- transacao

    def _guardar_alocacao(self, page_id: int) -> None:
        if self.em_transacao:
            self._alteracoes_pendentes += 1

    def _iniciar(self) -> Resultado:
        if self.em_transacao:
            raise ErroSQL("ja' existe uma transacao aberta")
        self.em_transacao = True
        self._antes = {}
        self._n_paginas_antes = self.pager.n_paginas
        return Resultado(mensagem="transacao iniciada")

    def _confirmar(self) -> Resultado:
        if not self.em_transacao:
            raise ErroSQL("COMMIT sem BEGIN")
        self.em_transacao = False
        self._commit()
        self._antes = {}
        return Resultado(mensagem="commit ok")

    def _desfazer(self) -> Resultado:
        """ROLLBACK nao restaura disco: nada nao-commitado chegou la.

        As alteracoes vivem em `self.sujos` e `Tabela.paginas_sujas` ate' o
        commit. Descartar a memoria e' mais seguro do que reescrever paginas
        antigas: uma queda no meio da restauracao deixaria metade do estado
        velho e metade do novo, sem WAL para consertar.
        """
        if not self.em_transacao:
            raise ErroSQL("ROLLBACK sem BEGIN")
        if getattr(self, "em_snapshot", False):
            self.pager.encerrar_snapshot()
            self.pager.recarregar()
            self.catalogo = Catalogo(self.pager)
            self._tabelas.clear()
            self.em_snapshot = False
            self.em_transacao = False
            return Resultado(mensagem="snapshot encerrado")
        self.sujos.clear()
        for tabela in self._tabelas.values():
            tabela.paginas_sujas.clear()
        self._tabelas.clear()
        self.pager._cache.clear()

        if self.pager.n_paginas > self._n_paginas_antes:
            self.pager.n_paginas = self._n_paginas_antes
            self.pager.arquivo.truncate(self._n_paginas_antes * self.pager.page_size)

        self.pager.escrever(PAGINA_CABECALHO, self.pager.cabecalho_bytes())
        self.pager.sincronizar()
        self.catalogo = Catalogo(self.pager)
        self.em_transacao = False
        self._antes = {}
        return Resultado(mensagem="rollback ok")

    # ------------------------------------------------------------- ciclo de vida

    def fechar(self) -> None:
        if self.em_transacao:
            self._desfazer()
        self._commit()
        if getattr(self, "_commits_pendentes", 0):
            # fechamento limpo: grava o que estava coberto so' pelo WAL e zera o log
            self.pager.sincronizar()
            self.wal.limpar()
            self._commits_pendentes = 0
        self.wal.fechar()
        if self._trava_processo is not None:
            try:
                self._trava_processo.flock(self.pager.arquivo.fileno(), self._trava_processo.LOCK_UN)
            except OSError:  # pragma: no cover
                pass
        self.pager.fechar()
        with _guarda_abertos:
            _abertos[self._chave_aberto] = max(0, _abertos.get(self._chave_aberto, 1) - 1)

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_exc) -> None:
        self.fechar()

    # ------------------------------------------------------------------- commit

    def _commit(self) -> None:
        if getattr(self, "em_snapshot", False):
            self.pager.encerrar_snapshot()
            self.pager.recarregar()
            self.catalogo = Catalogo(self.pager)
            self._tabelas.clear()
            self.em_snapshot = False
            self.em_transacao = False
            return
        for tabela in self._tabelas.values():
            for page_id, dados in tabela.paginas_sujas.items():
                self.sujos[page_id] = dados
            tabela.paginas_sujas.clear()

        if self.catalogo.sujo:
            self.sujos.update(self.catalogo.paginas())

        if self.sujos:
            self.pager.lsn += 1
            self.sujos[PAGINA_CABECALHO] = self.pager.cabecalho_bytes()
            self.wal.registrar_lote(self.sujos)   # fsync do WAL: commit esta' garantido
            for page_id in sorted(self.sujos):
                self.pager.escrever(page_id, bytearray(self.sujos[page_id]))
            # checkpoint em lote: o fsync do arquivo principal e' caro (uma ida ao disco),
            # entao pagamos ele a cada N commits em vez de a cada commit. O WAL cobre o meio.
            self._commits_pendentes = getattr(self, "_commits_pendentes", 0) + 1
            if self._commits_pendentes >= 256:
                self.pager.sincronizar()
                self.wal.limpar()
                self._commits_pendentes = 0
            self.sujos.clear()
            self.catalogo.sujo = False

        # indice reconstruido/comprimido tambem precisa virar estado limpo
        if getattr(self, "_indices_sujos", False):
            self._indices_sujos = False

    # ------------------------------------------------------------------ vacuum

    def _analyze(self, comando: Dict) -> Resultado:
        """Coleta estatisticas (linhas, min/max, distintos) para o planejador."""
        nomes = [comando["tabela"]] if comando.get("tabela") else list(self.catalogo.tabelas())
        if not nomes:
            raise ErroSQL("nao ha tabela para analisar")
        resumo = []
        for nome in nomes:
            meta = self._meta(nome)
            tabela = self._tabela(meta["nome"])
            total = 0
            brutos: Dict[str, Dict] = {}
            for _rid, linha in tabela.registros():
                total += 1
                for coluna in self._colunas(meta):
                    valor = linha.get(coluna)
                    if valor is None:
                        continue
                    acumulado = brutos.setdefault(coluna, {"vistos": set(), "min": valor, "max": valor})
                    if len(acumulado["vistos"]) <= 512:
                        acumulado["vistos"].add(valor)
                    try:
                        if valor < acumulado["min"]:
                            acumulado["min"] = valor
                        if valor > acumulado["max"]:
                            acumulado["max"] = valor
                    except TypeError:
                        pass
            colunas = {}
            for coluna, dados in brutos.items():
                colunas[coluna] = {
                    "distintos": len(dados["vistos"]),
                    "min": dados["min"],
                    "max": dados["max"],
                }
            meta["estatisticas"] = {"linhas": total, "colunas": colunas}
            self.catalogo.marcar_sujo()
            resumo.append("%s: %d linha(s), %d coluna(s)" % (meta["nome"], total, len(colunas)))
        return Resultado(mensagem="estatisticas coletadas — " + "; ".join(resumo))

    def _estimar_faixa(self, meta: Dict, coluna: str, operador: str, valor: Any) -> Optional[float]:
        """Estimativa grosseira de quantas linhas um filtro de faixa devolve."""
        estatisticas = meta.get("estatisticas") or {}
        total = estatisticas.get("linhas") or 0
        info = (estatisticas.get("colunas") or {}).get(coluna)
        if not total or not info:
            return None
        minimo, maximo = info.get("min"), info.get("max")
        if minimo is None or maximo is None:
            return None
        try:
            if maximo == minimo:
                fracao = 1.0
            elif operador in (">", ">="):
                fracao = (maximo - valor) / float(maximo - minimo)
            elif operador in ("<", "<="):
                fracao = (valor - minimo) / float(maximo - minimo)
            else:
                return None
        except (TypeError, ValueError, ZeroDivisionError):
            return None
        return max(0.0, min(1.0, fracao)) * total

    def vacuum(self) -> Resultado:
        """Reescreve o arquivo do zero: so' as paginas vivas continuam.

        Nao existe free list no motor (pagina liberada nunca volta), entao o
        espaco de DROP TABLE/ALTER TABLE e' recuperado aqui: le' tudo, grava num
        arquivo temporario com heaps e indices compactos e troca no lugar.
        """
        if self.em_transacao:
            raise ErroSQL("VACUUM nao roda dentro de transacao")
        self._commit()
        antes = self.pager.n_paginas
        temporario = str(self.caminho) + ".vacuum"
        for extra in ("", "-wal"):
            try:
                os.remove(temporario + extra)
            except OSError:
                pass

        novo = Database(temporario, sincronizar=self.wal.sincronizar_cada_commit, travar=False)
        try:
            tabelas = []
            for nome in self.catalogo.tabelas():
                meta = self._meta(nome)
                meta_novo = novo.catalogo.criar_tabela(
                    nome,
                    [dict(coluna) for coluna in meta["colunas"] if not coluna.get("oculta")],
                    meta.get("pk"),
                )
                meta_novo["estrangeiras"] = list(meta.get("estrangeiras") or [])
                for info in self._indices(meta):
                    arvore, raiz = ArvoreB.criar(novo.pager, novo.sujos)
                    meta_novo["indices"].append(
                        {
                            "nome": info["nome"],
                            "coluna": info["coluna"],
                            "raiz": raiz,
                            "unico": bool(info.get("unico")),
                            "tipo": info.get("tipo", "valor"),
                        }
                    )
                novo.catalogo.marcar_sujo()
                tabelas.append((meta, meta_novo, list(self._tabela(nome).registros())))

            for _meta, meta_novo, registros in tabelas:
                tabela_nova = novo._tabela(meta_novo["nome"])
                for _rid, linha in registros:
                    rid = tabela_nova.inserir(dict(linha))
                    novo._inserir_indices(meta_novo, linha, rid)
            novo._commit()
        finally:
            novo.fechar()

        self.pager.fechar()
        self.wal.fechar()
        os.replace(temporario, str(self.caminho))
        for extra in ("-wal",):
            try:
                os.remove(str(self.caminho) + extra)
            except OSError:
                pass
        self.__init__(self.caminho)
        depois = self.pager.n_paginas
        return Resultado(
            mensagem="vacuum: %d -> %d paginas (%d KB -> %d KB)"
            % (antes, depois, antes * 4, depois * 4)
        )

    def _vacuum_sql(self) -> Resultado:
        return self.vacuum()

    # ---------------------------------------------------------------- utilidades

    def _meta(self, nome: str) -> Dict:
        meta = self.catalogo.tabela(nome)
        if meta is None:
            raise ErroSQL("tabela '%s' nao existe" % nome)
        return meta

    def _tabela(self, nome: str) -> Tabela:
        meta = self._meta(nome)
        chave = meta["nome"]
        if chave not in self._tabelas:
            self._tabelas[chave] = Tabela(self.pager, meta, CodificadorBinario(meta))
        return self._tabelas[chave]

    def _colunas(self, meta: Dict) -> List[str]:
        return [coluna["nome"] for coluna in meta["colunas"] if not coluna.get("oculta")]

    def _tipo(self, meta: Dict, coluna: str) -> str:
        for info in meta["colunas"]:
            if info["nome"] == coluna:
                return TIPOS_NORMALIZADOS[info["tipo_bruto"]]
        raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))

    def _coagir(self, meta: Dict, linha: Dict) -> Dict:
        tipos = {coluna["nome"]: TIPOS_NORMALIZADOS[coluna["tipo_bruto"]] for coluna in meta["colunas"]}
        resultado = {}
        for nome, valor in linha.items():
            if nome == "_rid":
                continue
            if nome not in tipos:
                raise ErroSQL("coluna '%s' nao existe em %s" % (nome, meta["nome"]))
            resultado[nome] = None if valor is None else CONVERSORES[tipos[nome]](valor, nome)

        for coluna in tipos:
            if coluna not in resultado:
                resultado[coluna] = None

        chave = meta.get("pk")
        if chave and resultado.get(chave) is None:
            raise ErroSQL("coluna %s e' chave primaria e nao aceita NULL" % chave)
        return resultado

    # ----------------------------------------------------------------- indices

    def _indices(self, meta: Dict) -> List[Dict]:
        indices = meta.get("indices")
        if not indices:
            indices = []
            meta["indices"] = indices
        return indices

    def _indice_por_nome(self, meta: Dict, nome: str) -> Optional[Dict]:
        for info in self._indices(meta):
            if info.get("nome") == nome:
                return info
        return None

    def _indice_da_coluna(self, meta: Dict, coluna: str) -> Optional[Dict]:
        for info in self._indices(meta):
            if info.get("coluna") == coluna:
                return info
        return None

    def _arvore(self, info: Dict) -> ArvoreB:
        chave = (info.get("nome"), info["raiz"])
        arvore = self._arvores.get(chave)
        if arvore is None:
            arvore = ArvoreB(self.pager, info["raiz"], self.sujos)
            if len(self._arvores) > 64:
                self._arvores.clear()
            self._arvores[chave] = arvore
        return arvore

    def _sincronizar_raiz(self, info: Dict, arvore: ArvoreB) -> None:
        if info.get("raiz") != arvore.raiz:
            info["raiz"] = arvore.raiz
            self.catalogo.marcar_sujo()

    def _chave(self, meta: Dict, info: Dict, valor: Any, rid: int) -> bytes:
        bruto = codificar(valor, self._tipo(meta, info["coluna"]))
        return bruto + struct.pack(">Q", (int(rid) & 0xFFFFFFFFFFFFFFFF) ^ 0x8000000000000000)

    def _prefixo(self, meta: Dict, info: Dict, valor: Any) -> bytes:
        return codificar(valor, self._tipo(meta, info["coluna"]))

    def _entradas_indice(self, meta: Dict, linha: Dict, rid: int) -> List[Tuple[Dict, bytes]]:
        saida = []
        for info in self._indices(meta):
            valor = linha.get(info["coluna"])
            if valor is None:
                continue  # NULL nao entra no indice
            if info.get("tipo") in ("trigram", "bigram"):
                for grama in self._gramas(str(valor).lower(), info.get("n", 3)):
                    saida.append((info, self._chave(meta, info, grama, rid)))
                continue
            saida.append((info, self._chave(meta, info, valor, rid)))
        return saida

    @staticmethod
    def _gramas(texto: str, n: int = 3) -> List[str]:
        """n-gramas distintos de um texto: 'banana' com n=3 -> ana, ban, nan."""
        if len(texto) < n:
            return []
        return sorted({texto[i : i + n] for i in range(len(texto) - n + 1)})

    def _checar_unico(self, meta: Dict, linha: Dict, ignorar_rid: Optional[int] = None) -> None:
        for info in self._indices(meta):
            if not info.get("unico"):
                continue
            valor = linha.get(info["coluna"])
            if valor is None:
                continue
            arvore = self._arvore(info)
            prefixo = self._prefixo(meta, info, valor)
            for rid in arvore.buscar_todos(prefixo):
                if rid != ignorar_rid:
                    raise ErroSQL(
                        "indice unico %s: valor %r repetido em %s.%s"
                        % (info["nome"], valor, meta["nome"], info["coluna"])
                    )

    def _inserir_indices(self, meta: Dict, linha: Dict, rid: int) -> None:
        for info, chave in self._entradas_indice(meta, linha, rid):
            arvore = self._arvore(info)
            arvore.inserir(chave, rid)
            self._sincronizar_raiz(info, arvore)

    def _remover_indices(self, meta: Dict, linha: Dict, rid: int) -> None:
        for info, chave in self._entradas_indice(meta, linha, rid):
            arvore = self._arvore(info)
            arvore.remover(chave)
            self._sincronizar_raiz(info, arvore)

    # ------------------------------------------------------------------ plano

    def _plano(self, meta: Dict, onde: Optional[Dict]) -> Optional[List[int]]:
        """Tenta resolver o WHERE inteiro por indice. None = varredura."""
        if onde is None:
            return None
        if onde.get("op") == "and":
            esquerda = self._plano(meta, onde.get("esquerda"))
            direita = self._plano(meta, onde.get("direita"))
            if esquerda is None:
                return direita
            if direita is None:
                return esquerda
            conjunto = set(direita)
            return [rid for rid in esquerda if rid in conjunto]
        return self._plano_simples(meta, onde)

    def _plano_simples(self, meta: Dict, onde: Dict) -> Optional[List[int]]:
        if onde.get("op") != "cmp":
            return None
        esquerda = onde.get("esquerda") or {}
        direita = onde.get("direita") or {}
        if esquerda.get("op") != "col" or direita.get("op") != "lit":
            return None
        coluna = esquerda["nome"].split(".")[-1]
        info = self._indice_da_coluna(meta, coluna)
        if info is None:
            return None
        valor = direita.get("valor")
        if valor is None:
            return None
        try:
            prefixo = self._prefixo(meta, info, valor)
        except (TypeError, ValueError):
            return None

        operador = onde.get("operador")
        if operador in (">", ">=", "<", "<="):
            estimativa = self._estimar_faixa(meta, coluna, operador, valor)
            if estimativa is not None:
                self._estimativa_plano = int(estimativa)
                if estimativa > 0.25 * (meta.get("estatisticas") or {}).get("linhas", 0):
                    return None  # faixa larga: varrer sai mais barato que pular por rid
        arvore = self._arvore(info)
        self._estimativa_plano = None
        if operador == "=":
            return arvore.buscar_todos(prefixo)
        if operador in (">", ">=", "<", "<="):
            if operador == ">":
                inicio, fim = prefixo + b"\x00" * 8, None
                resultados = arvore.faixa(inicio, fim)
                resultados = [item for item in resultados if item[0] != prefixo + b"\x00" * 8]
            elif operador == ">=":
                resultados = arvore.faixa(prefixo + b"\x00" * 8, None)
            elif operador == "<":
                resultados = arvore.faixa(None, prefixo)
                resultados = [item for item in resultados if item[0] < prefixo + b"\x00" * 8]
            else:
                resultados = arvore.faixa(None, prefixo + b"\xff" * 8)
            return [rid for _chave, rid in resultados]
        return None

    def _plano_like(self, meta: Dict, onde: Optional[Dict]) -> Optional[List[int]]:
        """LIKE 'prefixo%' em coluna TEXT indexada vira faixa no B+tree."""
        if onde is None or onde.get("op") != "like":
            return None
        esquerda = onde.get("esquerda") or {}
        direita = onde.get("direita") or {}
        if esquerda.get("op") != "col" or direita.get("op") != "lit":
            return None
        coluna = esquerda["nome"].split(".")[-1]
        info = self._indice_da_coluna(meta, coluna)
        if info is None or self._tipo(meta, coluna) != "TEXT":
            return None
        prefixo_texto = _prefixo_like(direita.get("valor"))
        if not prefixo_texto:
            return self._plano_trigram(meta, coluna, direita.get("valor"))
        arvore = self._arvore(info)
        inicio = codificar(prefixo_texto, "TEXT")
        # ultimo prefixo possivel: incrementa o ultimo byte e corta
        bruto = bytearray(inicio)
        while bruto and bruto[-1] == 0xFF:
            bruto.pop()
        if not bruto:
            resultados = arvore.faixa(inicio, None)
        else:
            bruto[-1] += 1
            resultados = arvore.faixa(inicio, bytes(bruto) + b"\xff" * 8)
        return [rid for _chave, rid in resultados]

    def _indice_grama(self, meta: Dict, coluna: str, padrao: Any) -> Optional[Dict]:
        """Indice de n-gramas que resolve este LIKE (o de 3 letras e' mais seletivo)."""
        if not isinstance(padrao, str):
            return None
        candidatos = [info for info in self._indices(meta)
                      if info.get("tipo") in ("trigram", "bigram") and info["coluna"] == coluna]
        candidatos.sort(key=lambda info: -info.get("n", 3))
        for candidato in candidatos:
            n = candidato.get("n", 3)
            if any(len(trecho) >= n for trecho in padrao.split("%")):
                return candidato
        return None

    def _plano_trigram(self, meta: Dict, coluna: str, padrao: str) -> Optional[List[int]]:
        """LIKE '%algo%' em coluna com indice de n-gramas: intersecta os pedacos.

        TRIGRAM resolve a partir de 3 letras; BIGRAM resolve 2. Se os dois existem,
        o de 3 letras e' mais seletivo e vai primeiro.
        """
        if not isinstance(padrao, str):
            return None
        info = self._indice_grama(meta, coluna, padrao)
        if info is None:
            return None
        n = info.get("n", 3)
        trechos = [trecho for trecho in padrao.split("%") if len(trecho) >= n]
        if not trechos:
            return None
        maior = max(trechos, key=len)
        gramas = self._gramas(maior.lower(), n)
        if not gramas:
            return None
        arvore = self._arvore(info)
        conjuntos = []
        for grama in gramas[:4]:  # usa no maximo 4 gramas por predicado
            chave = codificar(grama, "TEXT")
            rids = {rid for _chave, rid in arvore.faixa(chave, chave + b"\xff" * 8)}
            if not rids:
                return []
            conjuntos.append(rids)
        resultado = set.intersection(*conjuntos)
        return sorted(resultado)

    # -------------------------------------------------------------- expressoes

    def _coluna_do_nome(self, nome: str, linha: Dict, meta: Optional[Dict]) -> Any:
        if nome in linha:
            return linha[nome]
        if "." in nome:
            for externa in reversed(getattr(self, "_pilha_externa", [])):
                if nome in externa:
                    return externa[nome]
        curto = nome.split(".")[-1]
        if curto in linha:
            return linha[curto]
        if meta is not None and curto in [c["nome"] for c in meta["colunas"]]:
            return linha.get(curto)
        # subconsulta correlacionada: procura na linha da consulta de fora
        for externa in reversed(getattr(self, "_pilha_externa", [])):
            if curto in externa:
                return externa[curto]
        raise ErroSQL("coluna '%s' nao existe" % nome)

    def _valor(self, expr: Dict, linha: Dict, meta: Optional[Dict]) -> Any:
        op = expr["op"]
        if op == "lit":
            return expr["valor"]
        if op == "neg":
            valor = self._valor(expr["argumento"], linha, meta)
            return None if valor is None else -valor
        if op == "col":
            return self._coluna_do_nome(expr["nome"], linha, meta)
        if op == "and":
            esquerda = self._valor(expr["esquerda"], linha, meta)
            if not esquerda:
                return False
            return bool(self._valor(expr["direita"], linha, meta))
        if op == "or":
            esquerda = self._valor(expr["esquerda"], linha, meta)
            if esquerda:
                return True
            return bool(self._valor(expr["direita"], linha, meta))
        if op == "not":
            return not self._valor(expr["valor"], linha, meta)
        if op == "isnull":
            vazio = self._valor(expr["valor"], linha, meta) is None
            return (not vazio) if expr["negado"] else vazio
        if op == "like":
            alvo = self._valor(expr["esquerda"], linha, meta)
            padrao = self._valor(expr["direita"], linha, meta)
            if alvo is None or padrao is None:
                return False
            return bool(_padrao_like(str(padrao)).match(str(alvo)))
        if op == "in":
            alvo = self._valor(expr["esquerda"], linha, meta)
            if "subconsulta" in expr:
                return alvo in self._valores_subconsulta(expr["subconsulta"], linha)
            return alvo in expr["lista"]
        if op == "exists":
            return len(self._valores_subconsulta(expr["comando"], linha)) > 0
        if op == "subconsulta":
            valores = self._valores_subconsulta(expr["comando"], linha)
            return valores[0] if valores else None
        if op == "cmp":
            return self._comparar(
                expr["operador"],
                self._valor(expr["esquerda"], linha, meta),
                self._valor(expr["direita"], linha, meta),
            )
        if op in ("add", "sub", "mul", "div"):
            esquerda = self._valor(expr["esquerda"], linha, meta)
            direita = self._valor(expr["direita"], linha, meta)
            if esquerda is None or direita is None:
                return None
            if not isinstance(esquerda, (int, float)) or not isinstance(direita, (int, float)):
                raise ErroSQL("operacao aritmetica espera numeros")
            if op == "add":
                return esquerda + direita
            if op == "sub":
                return esquerda - direita
            if op == "mul":
                return esquerda * direita
            if direita == 0:
                raise ErroSQL("divisao por zero")
            return esquerda / direita
        if op == "agregado":
            nome = expr.get("_rotulo") or expr.get("rotulo")
            if nome and nome in linha:
                return linha[nome]
            raise ErroSQL("agregado usado fora de contexto de grupo")
        raise ErroSQL("expressao nao suportada: %s" % op)

    @staticmethod
    def _comparar(operador: str, esquerda: Any, direita: Any) -> bool:
        if esquerda is None or direita is None:
            return False
        try:
            if operador == "=":
                return esquerda == direita
            if operador in ("<>", "!="):
                return esquerda != direita
            if operador == "<":
                return esquerda < direita
            if operador == ">":
                return esquerda > direita
            if operador == "<=":
                return esquerda <= direita
            if operador == ">=":
                return esquerda >= direita
        except TypeError:
            return False
        raise ErroSQL("operador desconhecido: %s" % operador)

    # ---------------------------------------------------------------- comandos

    def execute(self, sql: str) -> Resultado:
        with self._trava:
            inicio = time.perf_counter()
            resultado = self._executar(sql)
            resultado.duracao_ms = (time.perf_counter() - inicio) * 1000
            return resultado

    def _ast(self, sql: str) -> Dict:
        comando = self._ast_cache.get(sql)
        if comando is None:
            comando = parse(sql)
            if len(self._ast_cache) > 256:
                self._ast_cache.clear()
            self._ast_cache[sql] = comando
        return comando

    def _executar(self, sql: str) -> Resultado:
        comando = self._ast(sql)
        tipo = comando["tipo"]

        if tipo == "begin":
            return self._iniciar()
        if tipo == "begin_snapshot":
            if self.em_transacao:
                raise ErroSQL("ja' existe transacao aberta")
            self._soltar_trava()
            try:
                paginas = self.pager.snapshot_otimista()
            except OSError as exc:
                self._reelevar_trava()
                raise ErroSQL(str(exc))
            self.em_transacao = True
            self.em_snapshot = True
            self._n_paginas_antes = self.pager.n_paginas
            return Resultado(
                mensagem="snapshot de leitura aberto (%d paginas congeladas)" % paginas
            )
        if tipo == "commit":
            return self._confirmar()
        if tipo == "rollback":
            return self._desfazer()

        if (
            tipo not in ("select", "uniao", "begin_snapshot")
            and self._trava_processo is not None
            and not self._tem_trava
        ):
            self._reelevar_trava()

        if self.em_snapshot and tipo not in ("select", "uniao", "commit", "rollback"):
            raise ErroSQL("snapshot de leitura: somente SELECT e COMMIT")
        if self.somente_leitura and tipo not in ("select", "uniao"):
            raise ErroSQL("banco aberto em modo somente leitura")

        try:
            if tipo == "create":
                resultado = self._create(comando)
            elif tipo == "create_index":
                resultado = self._create_index(comando)
            elif tipo == "drop_index":
                resultado = self._drop_index(comando)
            elif tipo == "drop":
                resultado = self._drop(comando)
            elif tipo == "insert":
                resultado = self._insert(comando)
            elif tipo == "select":
                resultado = self._explain(comando) if comando.get("explicar") else self._select(comando)
            elif tipo == "uniao":
                resultado = self._uniao(comando)
            elif tipo == "alter_add":
                resultado = self._alter_add(comando)
            elif tipo == "alter_drop":
                resultado = self._alter_drop(comando)
            elif tipo == "alter_rename":
                resultado = self._alter_rename(comando)
            elif tipo == "alter_rename_column":
                resultado = self._alter_rename_column(comando)
            elif tipo == "analyze":
                resultado = self._analyze(comando)
            elif tipo == "vacuum":
                resultado = self._vacuum_sql()
            elif tipo == "update":
                resultado = self._update(comando)
            elif tipo == "delete":
                resultado = self._delete(comando)
            else:  # pragma: no cover
                raise ErroSQL("comando nao suportado: %s" % tipo)
        except Exception:
            # erro no meio de uma transacao reverte tudo: deixar a sessao
            # "presa" numa transacao abortada e' pior que perder o lote
            if self.em_transacao:
                self._desfazer()
            else:
                self.sujos.clear()
            raise

        if not self.em_transacao:
            self._commit()
        return resultado

    # ------------------------------------------------------- integridade / alter

    def _valores_da_coluna(self, tabela_nome: str, coluna: str) -> set:
        meta = self._meta(tabela_nome)
        valores = set()
        for _rid, linha in self._tabela(meta["nome"]).registros():
            valores.add(linha.get(coluna))
        return valores

    def _checar_estrangeiras(self, meta: Dict, linha: Dict) -> None:
        for fk in meta.get("estrangeiras") or []:
            valor = linha.get(fk["coluna"])
            if valor is None:
                continue
            if valor not in self._valores_da_coluna(fk["tabela"], fk["coluna_ref"]):
                raise ErroSQL(
                    "chave estrangeira violada: %s.%s = %r nao existe em %s.%s"
                    % (meta["nome"], fk["coluna"], valor, fk["tabela"], fk["coluna_ref"])
                )

    def _checar_referencias(self, meta: Dict, linha: Dict) -> None:
        """Impede DELETE/UPDATE que deixaria filho apontando para nada."""
        for nome_filho in self.catalogo.tabelas():
            filho = self._meta(nome_filho)
            for fk in filho.get("estrangeiras") or []:
                if fk["tabela"] != meta["nome"]:
                    continue
                alvo = linha.get(fk["coluna_ref"])
                if alvo is None:
                    continue
                for _rid, filho_linha in self._tabela(filho["nome"]).registros():
                    if filho_linha.get(fk["coluna"]) == alvo:
                        raise ErroSQL(
                            "chave estrangeira: %s.%s ainda aponta para %s.%s = %r"
                            % (filho["nome"], fk["coluna"], meta["nome"], fk["coluna_ref"], alvo)
                        )

    def _reconstruir_indices(self, meta: Dict) -> None:
        tabela = self._tabela(meta["nome"])
        for info in self._indices(meta):
            arvore, raiz = ArvoreB.criar(self.pager, self.sujos)
            info["raiz"] = raiz
            for rid, linha in tabela.registros():
                valor = linha.get(info["coluna"])
                if valor is None:
                    continue
                arvore.inserir(self._chave(meta, info, valor, rid), rid)
        self.catalogo.marcar_sujo()

    def _alter_add(self, comando: Dict) -> Resultado:
        """ADD COLUMN nao toca nos dados: o DEFAULT e' aplicado na leitura."""
        meta = self._meta(comando["tabela"])
        coluna = comando["coluna"]
        if coluna in self._colunas(meta) or any(c["nome"] == coluna for c in meta["colunas"]):
            raise ErroSQL("coluna '%s' ja existe em %s" % (coluna, meta["nome"]))
        tipo_bruto = comando["tipo_bruto"]
        if tipo_bruto not in TIPOS_NORMALIZADOS:
            raise ErroSQL("tipo %s nao suportado" % tipo_bruto)

        meta["colunas"].append(
            {
                "nome": coluna,
                "tipo_bruto": tipo_bruto,
                "tipo": TIPOS_NORMALIZADOS[tipo_bruto],
                "pk": False,
                "default": comando.get("default"),
                "obrigatoria": bool(comando.get("obrigatoria")),
            }
        )
        self._tabelas.pop(meta["nome"], None)  # codec nasce com a coluna nova
        self.catalogo.marcar_sujo()
        return Resultado(
            mensagem="coluna %s adicionada em %s (sem reescrever as linhas existentes)"
            % (coluna, meta["nome"])
        )

    def _alter_drop(self, comando: Dict) -> Resultado:
        """DROP COLUMN apaga os bytes na hora: le' as linhas, remove a coluna e
        regrava. As paginas antigas voltam para a free list."""
        meta = self._meta(comando["tabela"])
        coluna = comando["coluna"]
        if coluna not in self._colunas(meta):
            raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))
        if coluna == meta.get("pk"):
            raise ErroSQL("nao da para remover a coluna da chave primaria")

        tabela = self._tabela(meta["nome"])
        linhas = [(rid, dict(linha)) for rid, linha in tabela.registros()]
        paginas_antigas = tabela.paginas()

        meta["colunas"] = [c for c in meta["colunas"] if c["nome"] != coluna]
        meta["indices"] = [i for i in self._indices(meta) if i["coluna"] != coluna]
        meta["estrangeiras"] = [
            fk for fk in (meta.get("estrangeiras") or []) if fk["coluna"] != coluna
        ]
        self._tabelas.pop(meta["nome"], None)
        tabela_nova = self._tabela(meta["nome"])

        for rid, _linha in linhas:
            tabela_nova.remover(rid)
        for _rid, linha in linhas:
            linha.pop(coluna, None)
            tabela_nova.inserir(linha)
        tabela_nova.compactar()
        em_uso = set(tabela_nova.paginas())
        for page_id in paginas_antigas:
            if page_id not in em_uso:
                self.pager.liberar(page_id)
        # compacta o arquivo: os bytes da coluna nao ficam no disco esperando VACUUM
        self._vacuum_sql()
        self._reconstruir_indices(meta)
        self.catalogo.marcar_sujo()
        return Resultado(
            mensagem="coluna %s removida de %s (%d linha(s) regravada(s))"
            % (coluna, meta["nome"], len(linhas))
        )

    def _alter_rename(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        novo = comando["novo"].lower()
        if self.catalogo.tabela(novo):
            raise ErroSQL("tabela '%s' ja existe" % novo)
        self.catalogo.dados["tabelas"][novo] = meta
        del self.catalogo.dados["tabelas"][meta["nome"]]
        meta["nome"] = novo
        self._tabelas.pop(comando["tabela"], None)
        self.catalogo.marcar_sujo()
        return Resultado(mensagem="tabela renomeada para %s" % novo)

    def _alter_rename_column(self, comando: Dict) -> Resultado:
        """RENAME COLUMN mexe so' no catalogo: a linha e' posicional."""
        meta = self._meta(comando["tabela"])
        antigo = comando["coluna"]
        novo = comando["novo"]
        if antigo not in self._colunas(meta):
            raise ErroSQL("coluna '%s' nao existe em %s" % (antigo, meta["nome"]))
        if novo in self._colunas(meta):
            raise ErroSQL("coluna '%s' ja existe" % novo)
        for coluna in meta["colunas"]:
            if coluna["nome"] == antigo:
                coluna["nome"] = novo
        if meta.get("pk") == antigo:
            meta["pk"] = novo
        for info in self._indices(meta):
            if info["coluna"] == antigo:
                info["coluna"] = novo
        for fk in meta.get("estrangeiras") or []:
            if fk["coluna"] == antigo:
                fk["coluna"] = novo
        self._tabelas.pop(meta["nome"], None)
        self.catalogo.marcar_sujo()
        return Resultado(mensagem="coluna %s renomeada para %s" % (antigo, novo))

    # ------------------------------------------------------------ DDL e DML

    def _create(self, comando: Dict) -> Resultado:
        colunas = []
        for coluna in comando["colunas"]:
            tipo_bruto = coluna["tipo_bruto"]
            if tipo_bruto not in TIPOS_NORMALIZADOS:
                raise ErroSQL("tipo %s nao suportado" % tipo_bruto)
            colunas.append(
                {
                    "nome": coluna["nome"],
                    "tipo_bruto": tipo_bruto,
                    "tipo": TIPOS_NORMALIZADOS[tipo_bruto],
                    "pk": bool(coluna.get("pk")),
                    "default": coluna.get("default"),
                    "obrigatoria": bool(coluna.get("obrigatoria")),
                }
            )
        if comando.get("se_nao_existir") and self.catalogo.tabela(comando["tabela"]):
            return Resultado(mensagem="tabela %s ja existe (ignorado)" % comando["tabela"])

        try:
            meta = self.catalogo.criar_tabela(comando["tabela"], colunas, comando.get("pk"))
        except CatalogError as exc:
            raise ErroSQL(str(exc))

        meta["estrangeiras"] = list(comando.get("estrangeiras") or [])
        self.catalogo.marcar_sujo()

        if meta.get("pk"):
            arvore, raiz = ArvoreB.criar(self.pager, self.sujos)
            meta["indices"] = [
                {
                    "nome": "pk_%s" % meta["pk"],
                    "coluna": meta["pk"],
                    "raiz": raiz,
                    "unico": True,
                }
            ]
            self.catalogo.marcar_sujo()
        else:
            meta["indices"] = []
            self.catalogo.marcar_sujo()
        return Resultado(mensagem="tabela %s criada" % comando["tabela"])

    def _create_index(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        coluna = comando["coluna"]
        if coluna not in self._colunas(meta):
            raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))
        if self._indice_por_nome(meta, comando["nome"]):
            if comando.get("se_nao_existir"):
                return Resultado(mensagem="indice %s ja existe (ignorado)" % comando["nome"])
            raise ErroSQL("indice '%s' ja existe" % comando["nome"])

        arvore, raiz = ArvoreB.criar(self.pager, self.sujos)
        info = {
            "nome": comando["nome"],
            "coluna": coluna,
            "raiz": raiz,
            "unico": bool(comando.get("unico")),
            "tipo": {"TRIGRAM": "trigram", "BIGRAM": "bigram"}.get(comando.get("usando"), "valor"),
        }
        if info["tipo"] in ("trigram", "bigram"):
            info["n"] = 3 if info["tipo"] == "trigram" else 2
            if self._tipo(meta, coluna) != "TEXT":
                raise ErroSQL("indice %s so' faz sentido em coluna TEXT" % comando.get("usando"))
        # popula com o que ja' existe: indice criado depois tem que ver o passado
        tabela = self._tabela(meta["nome"])
        vistos = set()
        for rid, linha in tabela.registros():
            valor = linha.get(coluna)
            if valor is None:
                continue
            if info["tipo"] in ("trigram", "bigram"):
                for grama in self._gramas(str(valor).lower(), info.get("n", 3)):
                    arvore.inserir(self._chave(meta, info, grama, rid), rid)
                continue
            if info["unico"]:
                if valor in vistos:
                    raise ErroSQL(
                        "nao da para criar indice unico: valor %r repetido em %s.%s"
                        % (valor, meta["nome"], coluna)
                    )
                vistos.add(valor)
            arvore.inserir(self._chave(meta, info, valor, rid), rid)

        self._indices(meta).append(info)
        self.catalogo.marcar_sujo()
        return Resultado(mensagem="indice %s criado em %s(%s)" % (comando["nome"], meta["nome"], coluna))

    def _drop_index(self, comando: Dict) -> Resultado:
        nome = comando["nome"]
        for meta_nome in self.catalogo.tabelas():
            meta = self._meta(meta_nome)
            info = self._indice_por_nome(meta, nome)
            if info is None:
                continue
            if info.get("coluna") == meta.get("pk"):
                raise ErroSQL("indice da chave primaria nao pode ser removido")
            for page_id in self._arvore(info).paginas():
                self.pager.liberar(page_id)
            meta["indices"].remove(info)
            self.catalogo.marcar_sujo()
            return Resultado(mensagem="indice %s removido" % nome)
        if comando.get("se_existir"):
            return Resultado(mensagem="indice %s nao existia (ignorado)" % nome)
        raise ErroSQL("indice '%s' nao existe" % nome)

    def _drop(self, comando: Dict) -> Resultado:
        nome = comando["tabela"]
        meta_antiga = self.catalogo.tabela(nome)
        if meta_antiga is not None:
            try:
                paginas = list(self._tabela(nome).paginas())
                for info in self._indices(meta_antiga):
                    paginas.extend(self._arvore(info).paginas())
                for page_id in paginas:
                    self.pager.liberar(page_id)
                self._tabelas.pop(nome, None)
            except Exception:  # pragma: no cover - tabela meio criada
                pass
        if not self.catalogo.remover_tabela(nome):
            if comando.get("se_existir"):
                return Resultado(mensagem="tabela %s nao existia (ignorado)" % nome)
            raise ErroSQL("tabela '%s' nao existe" % nome)
        self._tabelas.pop(nome, None)
        return Resultado(mensagem="tabela %s removida" % nome)

    def _insert(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        tabela = self._tabela(meta["nome"])
        colunas_meta = self._colunas(meta)
        colunas = comando["colunas"]

        if colunas is not None:
            for coluna in colunas:
                if coluna not in colunas_meta:
                    raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))

        inseridas = 0
        for valores in comando["linhas"]:
            if colunas is None:
                if len(valores) != len(colunas_meta):
                    raise ErroSQL(
                        "INSERT sem colunas espera %d valores, recebeu %d"
                        % (len(colunas_meta), len(valores))
                    )
                linha = dict(zip(colunas_meta, valores))
            else:
                if len(valores) != len(colunas):
                    raise ErroSQL(
                        "INSERT espera %d valores para as colunas informadas, recebeu %d"
                        % (len(colunas), len(valores))
                    )
                linha = dict(zip(colunas, valores))

            for coluna_meta in meta["colunas"]:
                nome = coluna_meta["nome"]
                if nome not in linha or linha[nome] is None:
                    if coluna_meta.get("default") is not None:
                        linha[nome] = coluna_meta["default"]
                    elif coluna_meta.get("obrigatoria") and nome not in linha:
                        raise ErroSQL("coluna '%s' e' NOT NULL" % nome)
            linha = self._coagir(meta, linha)
            self._checar_unico(meta, linha)
            self._checar_estrangeiras(meta, linha)
            try:
                rid = tabela.inserir(linha)
            except PaginaCheia as exc:
                raise ErroSQL(str(exc))
            self._inserir_indices(meta, linha, rid)
            self.catalogo.marcar_sujo()
            inseridas += 1
        return Resultado(afetadas=inseridas, mensagem="%d linha(s) inserida(s)" % inseridas)

    # ---------------------------------------------------------------- selecao

    def _rotulo_item(self, item: Dict) -> str:
        if item.get("alias"):
            return item["alias"]
        if item["tipo"] == "coluna":
            return item["nome"]
        if item["tipo"] == "agregado":
            argumento = item.get("argumento") or {}
            if argumento.get("op") == "estrela":
                dentro = "*"
            else:
                dentro = argumento.get("nome", "?")
            prefixo = "distinct " if item.get("distinto") else ""
            return "%s(%s%s)" % (item["funcao"], prefixo, dentro)
        if item["tipo"] == "janela":
            return "%s() over" % item["funcao"]
        return "expr"

    def _linha_unica(self, alias: str, meta: Dict, linha: Dict) -> Dict:
        saida = {}
        for coluna in self._colunas(meta):
            valor = linha.get(coluna)
            saida["%s.%s" % (alias, coluna)] = valor
            saida.setdefault(coluna, valor)
        return saida

    def _carregar(self, meta: Dict) -> List[Dict]:
        tabela = self._tabela(meta["nome"])
        return [linha for _rid, linha in tabela.registros()]

    def _montar_linhas(self, comando: Dict, meta_principal: Dict) -> List[Dict]:
        alias = comando.get("alias") or meta_principal["nome"]
        linhas = [self._linha_unica(alias, meta_principal, linha) for linha in self._carregar(meta_principal)]

        for juncao in comando.get("joins") or []:
            meta_outra = self._meta(juncao["tabela"])
            alias_outra = juncao.get("alias") or meta_outra["nome"]
            outras = [self._linha_unica(alias_outra, meta_outra, linha) for linha in self._carregar(meta_outra)]
            condicao = juncao["condicao"]
            rapidas = self._hash_join(linhas, outras, condicao, alias_outra, juncao, meta_outra)
            if rapidas is not None:
                linhas = rapidas
                continue
            combinadas = []
            for base in linhas:
                casou = False
                for outra in outras:
                    misturada = dict(base)
                    misturada.update(outra)
                    if self._valor(condicao, misturada, None):
                        combinadas.append(misturada)
                        casou = True
                if not casou and juncao.get("tipo") == "left":
                    misturada = dict(base)
                    for coluna in self._colunas(meta_outra):
                        misturada["%s.%s" % (alias_outra, coluna)] = None
                        misturada.setdefault(coluna, None)
                    combinadas.append(misturada)
            linhas = combinadas
        return linhas

    @staticmethod
    def _igualdade_de_colunas(condicao: Optional[Dict]) -> Optional[Tuple[str, str]]:
        """Devolve (nome1, nome2) quando a condicao e' coluna = coluna."""
        if not condicao or condicao.get("op") != "cmp" or condicao.get("operador") != "=":
            return None
        esquerda = condicao.get("esquerda") or {}
        direita = condicao.get("direita") or {}
        if esquerda.get("op") != "col" or direita.get("op") != "col":
            return None
        return esquerda["nome"], direita["nome"]

    def _hash_join(self, linhas, outras, condicao, alias_outra, juncao, meta_outra):
        """Juncao por igualdade com tabela hash: O(n + m) em vez de O(n * m).

        Mantem a mesma ordem do nested loop (linha da base, depois as que casam),
        para nao mudar resultado de consulta que ja' funcionava.
        """
        if os.environ.get("TUBARAO_NO_HASH_JOIN"):
            return None
        partes = self._igualdade_de_colunas(condicao)
        if partes is None or not linhas or not outras:
            return None
        nome_a, nome_b = partes

        def alias_de(nome):
            return nome.split(".")[0] if "." in nome else None

        if alias_de(nome_a) == alias_outra and alias_de(nome_b) != alias_outra:
            nome_outra, nome_base = nome_a, nome_b
        elif alias_de(nome_b) == alias_outra and alias_de(nome_a) != alias_outra:
            nome_outra, nome_base = nome_b, nome_a
        else:
            return None

        indice = {}
        for outra in outras:
            chave = self._coluna_do_nome(nome_outra, outra, None)
            if chave is None:
                continue
            indice.setdefault(chave, []).append(outra)

        combinadas = []
        for base in linhas:
            chave = self._coluna_do_nome(nome_base, base, None)
            achados = indice.get(chave, ()) if chave is not None else ()
            if achados:
                for outra in achados:
                    misturada = dict(base)
                    misturada.update(outra)
                    combinadas.append(misturada)
            elif juncao.get("tipo") == "left":
                misturada = dict(base)
                for coluna in self._colunas(meta_outra):
                    misturada["%s.%s" % (alias_outra, coluna)] = None
                    misturada.setdefault(coluna, None)
                combinadas.append(misturada)
        return combinadas

    def _agregar(self, funcao: str, valores: List[Any], distinto: bool) -> Any:
        if funcao == "count":
            if distinto:
                return len({v for v in valores if v is not None})
            return len(valores)
        limpos = [v for v in valores if v is not None]
        if distinto:
            vistos = []
            for valor in limpos:
                if valor not in vistos:
                    vistos.append(valor)
            limpos = vistos
        if not limpos:
            return None
        if funcao == "sum":
            return sum(limpos)
        if funcao == "avg":
            return sum(limpos) / len(limpos)
        if funcao == "min":
            return min(limpos)
        if funcao == "max":
            return max(limpos)
        raise ErroSQL("agregado desconhecido: %s" % funcao)

    def _argumento(self, expr: Dict, grupo_linhas: List[Dict], meta: Optional[Dict]) -> List[Any]:
        if expr.get("op") == "estrela":
            return [1] * len(grupo_linhas)
        return [self._valor(expr, linha, meta) for linha in grupo_linhas]

    def _avaliar_grupo(self, expr: Dict, grupo_linhas: List[Dict], meta: Optional[Dict], rotulos: Dict[int, str]) -> Any:
        """Avalia expressao de HAVING: agregado calculado sobre o grupo inteiro."""
        op = expr.get("op")
        if op == "agregado":
            rotulo = rotulos.get(id(expr))
            if rotulo is None:
                rotulo = self._rotulo_item(
                    {
                        "tipo": "agregado",
                        "funcao": expr["funcao"],
                        "argumento": expr["argumento"],
                        "distinto": expr.get("distinto"),
                    }
                )
            valores = self._argumento(expr["argumento"], grupo_linhas, meta)
            return self._agregar(expr["funcao"], valores, bool(expr.get("distinto")))
        if op == "col":
            if not grupo_linhas:
                return None
            return self._valor(expr, grupo_linhas[0], meta)
        if op == "and":
            return bool(self._avaliar_grupo(expr["esquerda"], grupo_linhas, meta, rotulos)) and bool(
                self._avaliar_grupo(expr["direita"], grupo_linhas, meta, rotulos)
            )
        if op == "or":
            return bool(self._avaliar_grupo(expr["esquerda"], grupo_linhas, meta, rotulos)) or bool(
                self._avaliar_grupo(expr["direita"], grupo_linhas, meta, rotulos)
            )
        if op == "not":
            return not self._avaliar_grupo(expr["valor"], grupo_linhas, meta, rotulos)
        if op == "cmp":
            return self._comparar(
                expr["operador"],
                self._avaliar_grupo(expr["esquerda"], grupo_linhas, meta, rotulos),
                self._avaliar_grupo(expr["direita"], grupo_linhas, meta, rotulos),
            )
        if op == "like":
            alvo = self._avaliar_grupo(expr["esquerda"], grupo_linhas, meta, rotulos)
            padrao = self._avaliar_grupo(expr["direita"], grupo_linhas, meta, rotulos)
            if alvo is None or padrao is None:
                return False
            return bool(_padrao_like(str(padrao)).match(str(alvo)))
        if op == "isnull":
            vazio = self._avaliar_grupo(expr["valor"], grupo_linhas, meta, rotulos) is None
            return (not vazio) if expr.get("negado") else vazio
        return self._valor(expr, grupo_linhas[0] if grupo_linhas else {}, meta)

    def _mapa_colunas(self, meta: Dict, comando: Dict) -> Dict[str, List[str]]:
        mapa = {(comando.get("alias") or meta["nome"]): self._colunas(meta)}
        for juncao in comando.get("joins") or []:
            outra = self._meta(juncao["tabela"])
            mapa[juncao.get("alias") or outra["nome"]] = self._colunas(outra)
        return mapa

    def _validar_colunas(self, expr: Optional[Dict], mapa: Dict[str, List[str]]) -> None:
        if not expr:
            return
        if expr.get("op") == "col":
            nome = expr["nome"]
            if "." in nome:
                alias, curto = nome.split(".", 1)
                if alias not in mapa or curto not in mapa[alias]:
                    # subconsulta correlacionada: a coluna pode ser da consulta de fora
                    if getattr(self, "_pilha_externa", None):
                        return
                    raise ErroSQL("coluna '%s' nao existe" % nome)
            else:
                if not any(nome in colunas for colunas in mapa.values()):
                    if getattr(self, "_pilha_externa", None):
                        return
                    raise ErroSQL("coluna '%s' nao existe" % nome)
            return
        for chave in ("esquerda", "direita", "valor", "argumento"):
            if isinstance(expr.get(chave), dict):
                self._validar_colunas(expr[chave], mapa)

    def _valores_subconsulta(self, comando: Dict, linha_externa: Dict) -> List:
        """Roda o SELECT interno e devolve a primeira coluna de cada linha."""
        pilha = getattr(self, "_pilha_externa", None)
        if pilha is None:
            pilha = self._pilha_externa = []
        pilha.append(linha_externa)
        try:
            resultado = self._select(comando)
        finally:
            pilha.pop()
        if not resultado.colunas:
            return []
        chave = resultado.colunas[0]
        return [linha.get(chave) for linha in resultado.linhas]

    def _uniao(self, comando: Dict) -> Resultado:
        esquerda = (
            self._uniao(comando["esquerda"])
            if comando["esquerda"]["tipo"] == "uniao"
            else self._select(comando["esquerda"])
        )
        direita = (
            self._uniao(comando["direita"])
            if comando["direita"]["tipo"] == "uniao"
            else self._select(comando["direita"])
        )
        if len(esquerda.colunas) != len(direita.colunas):
            raise ErroSQL(
                "UNION espera o mesmo numero de colunas: %d e %d"
                % (len(esquerda.colunas), len(direita.colunas))
            )
        linhas = list(esquerda.linhas) + list(direita.linhas)
        if not comando.get("todos"):
            vistos = set()
            unicas = []
            for linha in linhas:
                chave = tuple(linha.get(nome) for nome in esquerda.colunas)
                if chave in vistos:
                    continue
                vistos.add(chave)
                unicas.append(linha)
            linhas = unicas

        for coluna, ascendente in reversed(comando.get("ordem_global") or []):
            curto = coluna.split(".")[-1]
            alvo = coluna if linhas and coluna in linhas[0] else curto
            if linhas and alvo not in linhas[0]:
                raise ErroSQL("ORDER BY coluna '%s' nao esta no resultado da uniao" % coluna)
            linhas.sort(
                key=lambda item, alvo=alvo: (item.get(alvo) is None, item.get(alvo)),
                reverse=not ascendente,
            )
        deslocamento = comando.get("offset_global") or 0
        if deslocamento:
            linhas = linhas[deslocamento:]
        if comando.get("limite_global") is not None:
            linhas = linhas[: comando["limite_global"]]

        return Resultado(
            colunas=esquerda.colunas,
            linhas=linhas,
            mensagem="%d linha(s) na uniao" % len(linhas),
        )

    def _explain(self, comando: Dict) -> Resultado:
        analisar = bool(comando.get("analisar"))
        colunas = ["passo", "tabela", "acesso", "indice", "linhas", "detalhe"]
        if analisar:
            colunas.append("tempo_ms")
        linhas = []
        passo = 1
        tabelas = [(comando.get("alias") or comando["tabela"], comando["tabela"])]
        for juncao in comando.get("joins") or []:
            tabelas.append((juncao.get("alias") or juncao["tabela"], juncao["tabela"]))
        for alias, nome in tabelas:
            meta = self._meta(nome)
            acesso = "SCAN"
            indice = None
            detalhe = "varredura sequencial do heap"
            if comando.get("onde") is not None:
                rids = self._plano_like(meta, comando["onde"])
                if rids is not None:
                    acesso = "INDEX RANGE"
                    indice = self._nome_indice_por_coluna(meta, comando["onde"])
                    detalhe = "LIKE com prefixo literal"
                    onde = comando["onde"]
                    coluna_like = ((onde.get("esquerda") or {}).get("nome") or "").split(".")[-1]
                    grama = self._indice_grama(meta, coluna_like, (onde.get("direita") or {}).get("valor"))
                    if grama is not None:
                        indice = grama["nome"]
                        detalhe = "LIKE com indice de %s" % (
                            "trigrama" if grama.get("n", 3) == 3 else "bigrama"
                        )
                else:
                    rids = self._plano(meta, comando["onde"])
                    if rids is not None:
                        acesso, detalhe = "INDEX SEEK", "predicado de igualdade ou faixa"
                        indice = self._nome_indice_por_coluna(meta, comando["onde"])
            total = sum(1 for _ in self._tabela(meta["nome"]).registros())
            if comando.get("joins"):
                igualdade = any(self._igualdade_de_colunas(j.get("condicao")) for j in comando["joins"])
                detalhe += " + hash join" if igualdade else " + nested loop join"
            if comando.get("grupo"):
                detalhe += " + agrupamento em memoria"
            if comando.get("ordem"):
                detalhe += " + ordenacao"
            linhas.append(
                {
                    "passo": passo,
                    "tabela": alias,
                    "acesso": acesso,
                    "indice": indice,
                    "linhas": total,
                    "detalhe": detalhe,
                }
            )
            passo += 1
        if analisar:
            inicio = time.perf_counter()
            copia = dict(comando)
            copia.pop("explicar", None)
            copia.pop("analisar", None)
            if copia.get("tipo") == "uniao":
                executado = self._uniao(copia)
            else:
                executado = self._select(copia)
            decorrido = (time.perf_counter() - inicio) * 1000.0
            for linha in linhas:
                linha["tempo_ms"] = round(decorrido, 3)
            mensagem = "%d linha(s) em %.3f ms" % (len(executado.linhas), decorrido)
            return Resultado(colunas=colunas, linhas=linhas, mensagem=mensagem)
        return Resultado(colunas=colunas, linhas=linhas, mensagem="plano calculado")

    def _nome_indice_por_coluna(self, meta: Dict, expr: Dict) -> Optional[str]:
        nome = None
        if expr.get("op") in ("cmp", "like", "in"):
            lado = expr.get("esquerda") or {}
            if lado.get("op") == "col":
                nome = lado.get("nome", "").split(".")[-1]
        for info in self._indices(meta):
            if info["coluna"] == nome:
                return info["nome"]
        return None

    def _select(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        itens = comando.get("colunas") or []
        joins = comando.get("joins") or []
        grupo = comando.get("grupo") or []
        tendo = comando.get("tendo")

        # caminho rapido: COUNT(*) sem filtro nao precisa decodificar linha
        if (
            not joins
            and comando.get("onde") is None
            and not grupo
            and not comando.get("ordem")
            and comando.get("limite") is None
            and len(itens) == 1
            and itens[0].get("tipo") == "agregado"
            and itens[0].get("funcao") == "count"
            and (itens[0].get("argumento") or {}).get("op") == "estrela"
            and not itens[0].get("distinto")
        ):
            total = self._tabela(meta["nome"]).contar()
            rotulo = self._rotulo_item(itens[0])
            return Resultado(colunas=[rotulo], linhas=[{rotulo: total}], afetadas=0)

        # caminho rapido: SELECT * de uma tabela, sem filtro/ordem/limite
        if (
            not joins
            and comando.get("onde") is None
            and not grupo
            and not comando.get("ordem")
            and comando.get("limite") is None
            and not comando.get("offset")
            and len(itens) == 1
            and itens[0].get("tipo") == "estrela"
        ):
            tabela = self._tabela(meta["nome"])
            visiveis = self._colunas(meta)
            saida_rapida = []
            for _rid, linha in tabela.registros():
                saida_rapida.append({coluna: linha.get(coluna) for coluna in visiveis})
            return Resultado(colunas=visiveis, linhas=saida_rapida, afetadas=0)

        mapa = self._mapa_colunas(meta, comando)
        for item in itens:
            if item.get("tipo") == "coluna":
                self._validar_colunas({"op": "col", "nome": item["nome"]}, mapa)
            elif item.get("tipo") == "janela":
                if isinstance(item.get("argumento"), str):
                    self._validar_colunas({"op": "col", "nome": item["argumento"]}, mapa)
                for coluna in item.get("particao") or []:
                    self._validar_colunas({"op": "col", "nome": coluna}, mapa)
                for coluna, _asc in item.get("ordem") or []:
                    self._validar_colunas({"op": "col", "nome": coluna}, mapa)
            elif item.get("argumento"):
                self._validar_colunas(item.get("argumento"), mapa)
        self._validar_colunas(comando.get("onde"), mapa)
        self._validar_colunas(tendo, mapa)
        for item in grupo:
            self._validar_colunas(item, mapa)

        tem_agregado = any(item.get("tipo") == "agregado" for item in itens) or (
            tendo is not None and self._tem_agregado(tendo)
        )
        for coluna, _asc in comando.get("ordem") or []:
            curto = coluna.split(".")[-1]
            if curto and curto not in self._colunas(meta):
                # pode ser alias de saida; validado depois da projecao
                continue

        alias = comando.get("alias") or meta["nome"]
        onde = comando.get("onde")

        if joins:
            linhas = self._montar_linhas(comando, meta)
            if onde is not None:
                linhas = [linha for linha in linhas if self._valor(onde, linha, None)]
        else:
            rids = None
            if onde is not None:
                rids = self._plano_like(meta, onde)
                if rids is None:
                    rids = self._plano(meta, onde)
            if rids is not None:
                tabela = self._tabela(meta["nome"])
                linhas = []
                for rid in rids:
                    linha = tabela.ler_rid(rid)
                    if linha is None:
                        continue
                    completa = self._linha_unica(alias, meta, linha)
                    if self._valor(onde, completa, meta):
                        linhas.append(completa)
            else:
                tabela = self._tabela(meta["nome"])
                linhas = []
                for _rid, linha in tabela.registros():
                    completa = self._linha_unica(alias, meta, linha)
                    if onde is None or self._valor(onde, completa, meta):
                        linhas.append(completa)

        # estrela: expande na ordem das colunas das tabelas envolvidas
        expandidos: List[Dict] = []
        for item in itens:
            if item.get("tipo") == "estrela":
                for coluna in self._colunas(meta):
                    expandidos.append({"tipo": "coluna", "nome": coluna})
                for juncao in joins:
                    outra = self._meta(juncao["tabela"])
                    alias_outra = juncao.get("alias") or outra["nome"]
                    for coluna in self._colunas(outra):
                        expandidos.append({"tipo": "coluna", "nome": "%s.%s" % (alias_outra, coluna)})
            else:
                expandidos.append(item)
        itens = expandidos or [{"tipo": "coluna", "nome": coluna} for coluna in self._colunas(meta)]

        rotulos: Dict[int, str] = {}
        for item in itens:
            if item.get("tipo") == "agregado":
                rotulos[id(item)] = self._rotulo_item(item)

        precisa_grupo = bool(grupo) or tem_agregado
        valores_janela: Dict[int, List] = {}
        if any(item.get("tipo") == "janela" for item in itens):
            valores_janela = self._calcular_janelas(itens, linhas, meta)
        saida: List[Dict] = []

        if precisa_grupo:
            baldes: Dict[Tuple, List[Dict]] = {}
            ordem_chaves: List[Tuple] = []
            for linha in linhas:
                chave = tuple(self._valor(item, linha, None) if item.get("tipo") != "coluna" else
                              self._coluna_do_nome(item["nome"], linha, meta) for item in grupo)
                if chave not in baldes:
                    baldes[chave] = []
                    ordem_chaves.append(chave)
                baldes[chave].append(linha)

            if not grupo and not linhas:
                # COUNT(*) sem GROUP BY devolve uma linha (0); SUM de vazio devolve NULL
                baldes[()] = []
                ordem_chaves.append(())

            for chave in ordem_chaves:
                membros = baldes[chave]
                base = membros[0] if membros else {}
                nova: Dict[str, Any] = {}
                for item in itens:
                    rotulo = self._rotulo_item(item)
                    if item.get("tipo") == "agregado":
                        valores = self._argumento(item["argumento"], membros, meta)
                        nova[rotulo] = self._agregar(item["funcao"], valores, bool(item.get("distinto")))
                    elif item.get("tipo") == "literal":
                        nova[rotulo] = item.get("valor")
                    else:
                        nova[rotulo] = self._valor(
                            {"op": "col", "nome": item["nome"]}, base, meta
                        )
                if tendo is not None and not self._avaliar_grupo(tendo, membros, meta, rotulos):
                    continue
                saida.append(nova)
        else:
            rotulos_itens = [self._rotulo_item(item) for item in itens]
            for indice, linha in enumerate(linhas):
                nova = {}
                for posicao, item in enumerate(itens):
                    rotulo = rotulos_itens[posicao]
                    if item.get("tipo") == "janela":
                        nova[rotulo] = valores_janela[id(item)][indice]
                    elif item.get("tipo") == "coluna":
                        nova[rotulo] = self._coluna_do_nome(item["nome"], linha, meta)
                    elif item.get("tipo") == "literal":
                        nova[rotulo] = item.get("valor")
                    elif item.get("tipo") == "expr":
                        nova[rotulo] = self._valor(item["expr"], linha, meta)
                    else:
                        nova[rotulo] = None
                saida.append(nova)

        colunas_saida = [self._rotulo_item(item) for item in itens]

        for coluna, ascendente in reversed(comando.get("ordem") or []):
            curto = coluna.split(".")[-1]
            alvo = coluna if coluna in (saida[0] if saida else {}) or any(coluna in linha for linha in saida) else curto
            if saida and alvo not in saida[0] and curto not in saida[0]:
                raise ErroSQL("ORDER BY coluna '%s' nao esta no resultado" % coluna)
            saida.sort(
                key=lambda item, alvo=alvo: (item.get(alvo) is None, item.get(alvo)),
                reverse=not ascendente,
            )

        deslocamento = comando.get("offset") or 0
        if deslocamento:
            saida = saida[deslocamento:]
        if comando.get("limite") is not None:
            saida = saida[: comando["limite"]]

        return Resultado(colunas=colunas_saida, linhas=saida, afetadas=0)

    def _calcular_janelas(self, itens: List[Dict], linhas: List[Dict], meta: Dict) -> Dict[int, List]:
        """ROW_NUMBER/RANK/DENSE_RANK/LAG/LEAD e agregados com OVER (...)."""
        from .parser import FUNCOES_JANELA  # noqa: F401  (documenta o conjunto aceito)

        resultado: Dict[int, List] = {}
        for item in itens:
            if item.get("tipo") != "janela":
                continue
            grupos: Dict[Tuple, List[int]] = {}
            for indice, linha in enumerate(linhas):
                chave = tuple(
                    self._coluna_do_nome(coluna, linha, meta) if isinstance(coluna, str) else None
                    for coluna in item.get("particao") or []
                )
                grupos.setdefault(chave, []).append(indice)

            valores: List = [None] * len(linhas)
            for indices in grupos.values():
                ordenados = self._ordenar_janela(list(indices), item, linhas, meta)
                funcao = item["funcao"]
                argumento = item.get("argumento")
                if funcao == "row_number":
                    for posicao, indice in enumerate(ordenados, start=1):
                        valores[indice] = posicao
                    continue
                if funcao in ("rank", "dense_rank"):
                    anterior = object()
                    rank = 0
                    denso = 0
                    for posicao, indice in enumerate(ordenados, start=1):
                        chave = tuple(
                            self._coluna_do_nome(coluna, linhas[indice], meta)
                            for coluna, _asc in item.get("ordem") or []
                        )
                        if chave != anterior:
                            rank = posicao
                            denso += 1
                            anterior = chave
                        valores[indice] = rank if funcao == "rank" else denso
                    continue
                if funcao in ("lag", "lead"):
                    valores_particao = [
                        self._coluna_do_nome(
                            argumento["nome"] if isinstance(argumento, dict) else argumento,
                            linhas[indice],
                            meta,
                        )
                        for indice in ordenados
                    ]
                    for posicao, indice in enumerate(ordenados):
                        alvo = posicao - 1 if funcao == "lag" else posicao + 1
                        valores[indice] = (
                            valores_particao[alvo] if 0 <= alvo < len(valores_particao) else None
                        )
                    continue
                # agregado com OVER
                if argumento is None or argumento.get("op") == "estrela":
                    numeros = [1 for _ in ordenados]
                else:
                    numeros = [
                        self._coluna_do_nome(
                            argumento["nome"] if isinstance(argumento, dict) else argumento,
                            linhas[indice],
                            meta,
                        )
                        for indice in ordenados
                    ]
                for posicao, indice in enumerate(ordenados):
                    recorte = numeros[: posicao + 1] if item.get("ordem") else numeros
                    valores[indice] = self._agregar(funcao, recorte, False)
            resultado[id(item)] = valores
        return resultado

    def _ordenar_janela(self, indices: List[int], item: Dict, linhas: List[Dict], meta: Dict) -> List[int]:
        """Ordena por varias colunas, ASC/DESC, com NULL sempre no fim."""
        for coluna, ascendente in reversed(item.get("ordem") or []):
            valores = {indice: self._coluna_do_nome(coluna, linhas[indice], meta) for indice in indices}
            nao_nulos = [indice for indice in indices if valores[indice] is not None]
            nulos = [indice for indice in indices if valores[indice] is None]
            nao_nulos.sort(key=lambda indice: valores[indice], reverse=not ascendente)
            indices = nao_nulos + nulos
        return indices

    def _tem_agregado(self, expr: Optional[Dict]) -> bool:
        if not expr:
            return False
        if expr.get("op") == "agregado":
            return True
        for chave in ("esquerda", "direita", "valor"):
            if isinstance(expr.get(chave), dict) and self._tem_agregado(expr[chave]):
                return True
        return False

    # ------------------------------------------------------------- atualizacao

    def _update(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        tabela = self._tabela(meta["nome"])
        colunas_meta = self._colunas(meta)

        alteracoes = {}
        for coluna, expressao in comando["sets"]:
            if coluna not in colunas_meta:
                raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))
            # SET aceita expressao: valor = valor + 10
            alteracoes[coluna] = expressao

        alvos = list(tabela.registros())
        if comando.get("onde") is not None:
            alvos = [
                (rid, linha)
                for rid, linha in alvos
                if self._valor(comando["onde"], linha, meta)
            ]

        afetadas = 0
        for rid, linha in alvos:
            nova = dict(linha)
            for coluna, expressao in alteracoes.items():
                nova[coluna] = (
                    self._valor(expressao, linha, meta) if isinstance(expressao, dict) else expressao
                )
            nova = self._coagir(meta, nova)
            self._checar_unico(meta, nova, ignorar_rid=rid)
            self._remover_indices(meta, linha, rid)
            tabela.atualizar(rid, nova)
            novo_rid = meta.pop("ultimo_rid_movido", rid)
            self._inserir_indices(meta, nova, novo_rid)
            self.catalogo.marcar_sujo()
            afetadas += 1
        return Resultado(afetadas=afetadas, mensagem="%d linha(s) atualizada(s)" % afetadas)

    def _delete(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        tabela = self._tabela(meta["nome"])
        alvos = list(tabela.registros())
        if comando.get("onde") is not None:
            alvos = [
                (rid, linha)
                for rid, linha in alvos
                if self._valor(comando["onde"], linha, meta)
            ]
        for rid, linha in alvos:
            self._checar_referencias(meta, linha)
            self._remover_indices(meta, linha, rid)
            tabela.remover(rid)
        self.catalogo.marcar_sujo()
        return Resultado(afetadas=len(alvos), mensagem="%d linha(s) removida(s)" % len(alvos))

    # ------------------------------------------------------------------ estado

    def tabelas(self) -> List[str]:
        return self.catalogo.tabelas()

    def schema(self, nome: str) -> Dict:
        meta = self._meta(nome)
        return {
            "tabela": meta["nome"],
            "colunas": [coluna for coluna in meta["colunas"] if not coluna.get("oculta")],
            "pk": meta.get("pk"),
            "indices": [
                {"nome": info["nome"], "coluna": info["coluna"], "unico": bool(info.get("unico"))}
                for info in self._indices(meta)
            ],
            "linhas": self._tabela(meta["nome"]).contar(),
            "heap_root": meta["heap_root"],
        }

    def estatisticas(self) -> Dict:
        tamanho = os.path.getsize(self.caminho) if self.caminho.exists() else 0
        wal = Path(str(self.caminho) + "-wal")
        return {
            "versao": __version__,
            "arquivo": str(self.caminho),
            "bytes": tamanho,
            "paginas": self.pager.n_paginas,
            "page_size": self.pager.page_size,
            "wal_bytes": wal.stat().st_size if wal.exists() else 0,
            "lsn": self.pager.lsn,
            "paginas_recuperadas_no_open": self.paginas_recuperadas,
            "em_transacao": self.em_transacao,
            "tabelas": {nome: self._tabela(nome).contar() for nome in self.catalogo.tabelas()},
        }

    def verificar(self) -> Dict:
        ruins = []
        for page_id in range(self.pager.n_paginas):
            try:
                self.pager.ler(page_id)
            except (PageCorrompida, IndexError) as exc:
                ruins.append({"pagina": page_id, "erro": str(exc)})
        return {"paginas": self.pager.n_paginas, "corrompidas": ruins}
