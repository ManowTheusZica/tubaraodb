"""Engine: junta pager, WAL, catalogo, heap e parser em um banco com autocommit.

Cada comando e' uma transacao: aplica no heap, despeja as paginas sujas no WAL
com fsync, so' depois escreve no arquivo do banco e trunca o WAL. Assim uma queda
no meio do comando ou nao aconteceu (nada no WAL) ou aparece inteira no proximo
open (redo). Nao existe commit parcial visivel.

v0.1 nao tem indice: todo SELECT varre o heap. E' o proximo milestone e esta'
documentado como tal, com o ganho medido que se espera dele.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .version import __version__
from .catalog import TIPOS_NORMALIZADOS, Catalogo, CatalogError
from .heap import PaginaCheia, Tabela
from .btree import ArvoreB
from .rowcodec import CodificadorBinario
from .pager import PAGINA_CABECALHO, PAGINA_CATALOGO, PageCorrompida, Pager
from .parser import ErroSintaxe, parse
from .wal import WAL


class ErroSQL(Exception):
    """Erro do usuario (tabela/coluna inexistente, tipo errado, PK duplicada)."""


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
    raise ErroSQL("coluna %s e' INT e recebeu %r" % (coluna, valor))


def _como_real(valor: Any, coluna: str) -> float:
    if isinstance(valor, bool):
        raise ErroSQL("coluna %s e' REAL e recebeu BOOL" % coluna)
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, str):
        try:
            return float(valor.strip().replace(",", "."))
        except ValueError:
            pass
    raise ErroSQL("coluna %s e' REAL e recebeu %r" % (coluna, valor))


def _como_bool(valor: Any, coluna: str) -> bool:
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)) and valor in (0, 1):
        return bool(valor)
    if isinstance(valor, str) and valor.strip().lower() in ("true", "false", "1", "0"):
        return valor.strip().lower() in ("true", "1")
    raise ErroSQL("coluna %s e' BOOL e recebeu %r" % (coluna, valor))


def _como_texto(valor: Any, coluna: str) -> str:
    if isinstance(valor, str):
        return valor
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (int, float)):
        return str(valor)
    raise ErroSQL("coluna %s e' TEXT e recebeu %r" % (coluna, valor))


CONVERSORES = {
    "INT": _como_int,
    "REAL": _como_real,
    "BOOL": _como_bool,
    "TEXT": _como_texto,
}


def _padrao_like(padrao: str) -> "re.Pattern":
    partes = []
    for caractere in padrao:
        if caractere == "%":
            partes.append(".*")
        elif caractere == "_":
            partes.append(".")
        else:
            partes.append(re.escape(caractere))
    return re.compile("^" + "".join(partes) + "$", re.DOTALL)


class Database:
    def __init__(self, caminho, sincronizar: bool = True):
        self.caminho = Path(caminho)
        self.pager = Pager(self.caminho)
        self.wal = WAL(str(self.caminho) + "-wal", self.pager.page_size, sincronizar)
        self.paginas_recuperadas = self.wal.recuperar(self.pager)
        self.catalogo = Catalogo(self.pager)
        self.sujos: Dict[int, bytearray] = {}
        self._tabelas: Dict[str, Tabela] = {}
        self._pk: Dict[str, Dict[Any, int]] = {}

    # ------------------------------------------------------------- ciclo de vida

    def fechar(self) -> None:
        self._commit()
        self.wal.fechar()
        self.pager.fechar()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_exc) -> None:
        self.fechar()

    # ------------------------------------------------------------------- commit

    def _commit(self) -> None:
        for tabela in self._tabelas.values():
            for page_id, dados in tabela.paginas_sujas.items():
                self.sujos[page_id] = dados
            tabela.paginas_sujas.clear()

        if self.catalogo.sujo:
            self.sujos[PAGINA_CATALOGO] = self.catalogo.bytes_pagina()

        if not self.sujos:
            return

        # a pagina 0 carrega o contador de paginas; entra em todo commit
        self.pager.lsn += 1
        self.sujos[PAGINA_CABECALHO] = self.pager.cabecalho_bytes()

        self.wal.registrar_lote(self.sujos)
        for page_id in sorted(self.sujos):
            self.pager.escrever(page_id, bytearray(self.sujos[page_id]))
        self.pager.sincronizar()
        self.wal.limpar()

        self.sujos.clear()
        self.catalogo.sujo = False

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
        return [coluna["nome"] for coluna in meta["colunas"]]

    def _coagir(self, meta: Dict, linha: Dict, ignorar_rid: Optional[int] = None) -> Dict:
        tipos = {coluna["nome"]: TIPOS_NORMALIZADOS[coluna["tipo_bruto"]] for coluna in meta["colunas"]}
        resultado = {}
        for nome, valor in linha.items():
            if nome == "_rid":
                continue
            if nome not in tipos:
                raise ErroSQL("coluna '%s' nao existe em %s" % (nome, meta["nome"]))
            if valor is None:
                resultado[nome] = None
                continue
            resultado[nome] = CONVERSORES[tipos[nome]](valor, nome)

        faltando = [coluna for coluna in tipos if coluna not in resultado]
        for coluna in faltando:
            resultado[coluna] = None

        chave = meta.get("pk")
        if chave:
            if resultado.get(chave) is None:
                raise ErroSQL("coluna %s e' chave primaria e nao aceita NULL" % chave)
            self._checar_pk(meta, resultado[chave], ignorar_rid)
        return resultado

    def _arvore(self, meta: Dict):
        """B+tree da chave primaria, se a tabela tiver uma."""
        indices = meta.get("indices") or []
        if not indices:
            return None
        info = indices[0]
        if info.get("coluna") != meta.get("pk"):
            return None
        return ArvoreB(self.pager, info["raiz"], self.sujos)

    def _sincronizar_raiz(self, meta: Dict, arvore) -> None:
        """Split da raiz muda a raiz da arvore: o catalogo precisa saber."""
        indices = meta.get("indices") or []
        if indices and indices[0].get("raiz") != arvore.raiz:
            indices[0]["raiz"] = arvore.raiz
            self.catalogo.marcar_sujo()

    def _rids_por_indice(self, meta: Dict, onde: Optional[Dict]) -> Optional[List[int]]:
        """Rids que satisfazem um predicado simples de chave primaria.

        Devolve None quando nao ha indice ou o predicado nao e' aproveitavel:
        o chamador cai para varredura sequencial.
        """
        chave = meta.get("pk")
        if not chave or onde is None or onde.get("op") != "cmp":
            return None
        arvore = self._arvore(meta)
        if arvore is None:
            return None

        esquerda = onde.get("esquerda") or {}
        direita = onde.get("direita") or {}
        operador = onde.get("operador")
        if esquerda.get("op") != "col" or esquerda.get("nome") != chave:
            return None

        valor = direita.get("valor") if direita.get("op") == "lit" else None
        if not isinstance(valor, int) or isinstance(valor, bool):
            return None

        if operador == "=":
            rid = arvore.buscar(valor)
            return [] if rid is None else [rid]
        if operador == ">":
            return [rid for _chave, rid in arvore.faixa(valor + 1, 2 ** 62)]
        if operador == ">=":
            return [rid for _chave, rid in arvore.faixa(valor, 2 ** 62)]
        if operador == "<":
            return [rid for _chave, rid in arvore.faixa(-(2 ** 62), valor - 1)]
        if operador == "<=":
            return [rid for _chave, rid in arvore.faixa(-(2 ** 62), valor)]
        return None

    def _indice_pk(self, meta: Dict) -> Dict[Any, int]:
        """Mapa valor->rid da chave primaria, montado na primeira necessidade.

        Evita varrer o heap a cada INSERT. E' cache, nao indice em disco: o B+tree
        persistente e' o proximo milestone; aqui o custo e' uma varredura por
        abertura de banco, nao uma por linha inserida.
        """
        chave = meta.get("pk")
        if not chave:
            return {}
        nome = meta["nome"]
        if nome not in self._pk:
            indice: Dict[Any, int] = {}
            for rid, linha in self._tabela(nome).registros():
                indice.setdefault(linha.get(chave), rid)
            self._pk[nome] = indice
        return self._pk[nome]

    def _checar_pk(self, meta: Dict, valor: Any, ignorar_rid: Optional[int] = None) -> None:
        chave = meta.get("pk")
        if not chave:
            return
        arvore = self._arvore(meta)
        if arvore is not None:
            rid = arvore.buscar(int(valor)) if isinstance(valor, int) else None
        else:
            rid = self._indice_pk(meta).get(valor)
        if rid is not None and rid != ignorar_rid:
            raise ErroSQL("chave primaria duplicada em %s: %r" % (chave, valor))

    # -------------------------------------------------------------- expressoes

    def _valor(self, expr: Dict, linha: Dict, meta: Dict) -> Any:
        op = expr["op"]
        if op == "lit":
            return expr["valor"]
        if op == "col":
            nome = expr["nome"]
            if nome not in self._colunas(meta):
                raise ErroSQL("coluna '%s' nao existe em %s" % (nome, meta["nome"]))
            return linha.get(nome)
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
            return alvo in expr["lista"]
        if op == "cmp":
            return self._comparar(
                expr["operador"],
                self._valor(expr["esquerda"], linha, meta),
                self._valor(expr["direita"], linha, meta),
            )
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

    def _validar_expr(self, expr: Dict, meta: Dict) -> None:
        """Valida nomes de coluna antes de varrer: tabela vazia nao pode esconder erro."""
        if expr is None:
            return
        op = expr["op"]
        if op == "col":
            if expr["nome"] not in self._colunas(meta):
                raise ErroSQL("coluna '%s' nao existe em %s" % (expr["nome"], meta["nome"]))
        for chave in ("esquerda", "direita", "valor"):
            if isinstance(expr.get(chave), dict):
                self._validar_expr(expr[chave], meta)

    def _filtrar(self, linhas: Iterable[Tuple[int, Dict]], onde: Optional[Dict], meta: Dict):
        for rid, linha in linhas:
            if onde is None or self._valor(onde, linha, meta):
                yield rid, linha

    # ---------------------------------------------------------------- comandos

    def execute(self, sql: str) -> Resultado:
        inicio = time.perf_counter()
        comando = parse(sql)
        tipo = comando["tipo"]
        if tipo == "create":
            resultado = self._create(comando)
        elif tipo == "drop":
            resultado = self._drop(comando)
        elif tipo == "insert":
            resultado = self._insert(comando)
        elif tipo == "select":
            resultado = self._select(comando)
        elif tipo == "update":
            resultado = self._update(comando)
        elif tipo == "delete":
            resultado = self._delete(comando)
        else:  # pragma: no cover - o parser so' gera os tipos acima
            raise ErroSQL("comando nao suportado: %s" % tipo)
        self._commit()
        resultado.duracao_ms = (time.perf_counter() - inicio) * 1000
        return resultado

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
                }
            )
        if comando.get("se_nao_existir") and self.catalogo.tabela(comando["tabela"]):
            return Resultado(mensagem="tabela %s ja existe (ignorado)" % comando["tabela"])

        try:
            meta = self.catalogo.criar_tabela(comando["tabela"], colunas, comando.get("pk"))
        except CatalogError as exc:
            raise ErroSQL(str(exc))

        if meta.get("pk"):
            arvore, raiz = ArvoreB.criar(self.pager, self.sujos)
            meta["indices"] = [{"nome": "pk_%s" % meta["pk"], "coluna": meta["pk"], "raiz": raiz}]
            self.catalogo.marcar_sujo()
        return Resultado(mensagem="tabela %s criada" % comando["tabela"])

    def _drop(self, comando: Dict) -> Resultado:
        nome = comando["tabela"]
        if not self.catalogo.remover_tabela(nome):
            if comando.get("se_existir"):
                return Resultado(mensagem="tabela %s nao existia (ignorado)" % nome)
            raise ErroSQL("tabela '%s' nao existe" % nome)
        self._tabelas.pop(nome, None)
        self._pk.pop(nome, None)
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

            linha = self._coagir(meta, linha)
            try:
                rid = tabela.inserir(linha)
            except PaginaCheia as exc:
                raise ErroSQL(str(exc))
            chave = meta.get("pk")
            if chave:
                arvore = self._arvore(meta)
                if arvore is not None:
                    arvore.inserir(int(linha.get(chave)), rid)
                    self._sincronizar_raiz(meta, arvore)
                else:
                    self._indice_pk(meta)[linha.get(chave)] = rid
            self.catalogo.marcar_sujo()
            inseridas += 1
        return Resultado(afetadas=inseridas, mensagem="%d linha(s) inserida(s)" % inseridas)

    def _select(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        tabela = self._tabela(meta["nome"])
        colunas_meta = self._colunas(meta)

        pedidas = comando["colunas"]
        if pedidas == ["*"]:
            pedidas = colunas_meta
        for coluna in pedidas:
            if coluna not in colunas_meta:
                raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))

        self._validar_expr(comando["onde"], meta)
        rids = self._rids_por_indice(meta, comando["onde"])
        if rids is not None:
            linhas = []
            for rid in rids:
                linha = tabela.ler_rid(rid)
                if linha is not None and self._valor(comando["onde"], linha, meta):
                    linhas.append({coluna: linha.get(coluna) for coluna in pedidas})
        else:
            linhas = [
                {coluna: linha.get(coluna) for coluna in pedidas}
                for _rid, linha in self._filtrar(tabela.registros(), comando["onde"], meta)
            ]

        for coluna, ascendente in reversed(comando["ordem"]):
            if coluna not in colunas_meta:
                raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))
            linhas.sort(
                key=lambda item: (item.get(coluna) is None, item.get(coluna)),
                reverse=not ascendente,
            )

        deslocamento = comando["offset"]
        if deslocamento:
            linhas = linhas[deslocamento:]
        if comando["limite"] is not None:
            linhas = linhas[: comando["limite"]]

        return Resultado(colunas=pedidas, linhas=linhas, afetadas=0)

    def _update(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        tabela = self._tabela(meta["nome"])
        colunas_meta = self._colunas(meta)

        alteracoes = {}
        for coluna, valor in comando["sets"]:
            if coluna not in colunas_meta:
                raise ErroSQL("coluna '%s' nao existe em %s" % (coluna, meta["nome"]))
            alteracoes[coluna] = valor

        self._validar_expr(comando["onde"], meta)
        alvos = list(self._filtrar(tabela.registros(), comando["onde"], meta))
        afetadas = 0
        for rid, linha in alvos:
            nova = dict(linha)
            nova.update(alteracoes)
            nova = self._coagir(meta, nova, ignorar_rid=rid)
            chave = meta.get("pk")
            if chave and chave in alteracoes:
                for outro_rid, outra in tabela.registros():
                    if outro_rid != rid and outra.get(chave) == nova.get(chave):
                        raise ErroSQL("chave primaria duplicada em %s: %r" % (chave, nova.get(chave)))
            anterior = linha.get(chave) if chave else None
            tabela.atualizar(rid, nova)
            if chave:
                novo_rid = meta.pop("ultimo_rid_movido", rid)
                arvore = self._arvore(meta)
                if arvore is not None:
                    if anterior != nova.get(chave) or novo_rid != rid:
                        arvore.remover(int(anterior))
                        arvore.inserir(int(nova.get(chave)), novo_rid)
                    rid = novo_rid
                else:
                    indice = self._indice_pk(meta)
                    if anterior != nova.get(chave):
                        if indice.get(anterior) == rid:
                            indice.pop(anterior, None)
                        indice[nova.get(chave)] = rid
            self.catalogo.marcar_sujo()
            afetadas += 1
        return Resultado(afetadas=afetadas, mensagem="%d linha(s) atualizada(s)" % afetadas)

    def _delete(self, comando: Dict) -> Resultado:
        meta = self._meta(comando["tabela"])
        tabela = self._tabela(meta["nome"])
        self._validar_expr(comando["onde"], meta)
        chave = meta.get("pk")
        rids = self._rids_por_indice(meta, comando["onde"])
        if rids is not None:
            alvos = []
            for rid in rids:
                linha = tabela.ler_rid(rid)
                if linha is not None and self._valor(comando["onde"], linha, meta or {}):
                    alvos.append((rid, linha))
        else:
            alvos = list(self._filtrar(tabela.registros(), comando["onde"], meta))

        arvore = self._arvore(meta) if chave else None
        indice = {} if arvore is not None else (self._indice_pk(meta) if chave else {})
        for rid, linha in alvos:
            tabela.remover(rid)
            if arvore is not None:
                arvore.remover(int(linha.get(chave)))
            elif chave and indice.get(linha.get(chave)) == rid:
                indice.pop(linha.get(chave), None)
        self.catalogo.marcar_sujo()
        return Resultado(afetadas=len(alvos), mensagem="%d linha(s) removida(s)" % len(alvos))

    # ------------------------------------------------------------------ estado

    def tabelas(self) -> List[str]:
        return self.catalogo.tabelas()

    def schema(self, nome: str) -> Dict:
        meta = self._meta(nome)
        return {
            "tabela": meta["nome"],
            "colunas": meta["colunas"],
            "pk": meta.get("pk"),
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
            "tabelas": {
                nome: self._tabela(nome).contar() for nome in self.catalogo.tabelas()
            },
        }

    def verificar(self) -> Dict:
        """Le todas as paginas e reporta checksum quebrado (comando `check`)."""
        ruins = []
        for page_id in range(self.pager.n_paginas):
            try:
                self.pager.ler(page_id)
            except (PageCorrompida, IndexError) as exc:
                ruins.append({"pagina": page_id, "erro": str(exc)})
        return {"paginas": self.pager.n_paginas, "corrompidas": ruins}
