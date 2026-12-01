"""Parser SQL por descida recursiva: texto -> AST em dicionarios.

Subconjunto de v0.1:

    CREATE TABLE t (id INT PRIMARY KEY, nome TEXT, preco REAL, ativo BOOL)
    DROP TABLE t
    INSERT INTO t [(col, ...)] VALUES (...), (...)
    SELECT col, ... | * FROM t [WHERE expr] [ORDER BY col [ASC|DESC], ...]
                                 [LIMIT n] [OFFSET n]
    UPDATE t SET col = valor, ... [WHERE expr]
    DELETE FROM t [WHERE expr]

Nao existe JOIN, GROUP BY, subquery nem ALTER. O que nao esta' na gramatica vira
erro com a posicao exata - silencio em parser de SQL e' pior que erro, porque o
usuario acha que a query rodou.

Operadores de comparacao: = <> != < > <= >=, LIKE, IS [NOT] NULL, IN (lista).
Logica: AND, OR, NOT e parenteses.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

PALAVRAS = {
    "SELECT",
    "FROM",
    "WHERE",
    "ORDER",
    "BY",
    "LIMIT",
    "OFFSET",
    "ASC",
    "DESC",
    "INSERT",
    "INTO",
    "VALUES",
    "UPDATE",
    "SET",
    "DELETE",
    "CREATE",
    "TABLE",
    "DROP",
    "PRIMARY",
    "KEY",
    "AND",
    "OR",
    "NOT",
    "NULL",
    "IS",
    "LIKE",
    "IN",
    "IF",
    "EXISTS",
    "TRUE",
    "FALSE",
}

TIPOS_SQL = {
    "INT",
    "INTEGER",
    "TEXT",
    "REAL",
    "FLOAT",
    "BOOL",
    "BOOLEAN",
    "VARCHAR",
}


class ErroSintaxe(Exception):
    def __init__(self, mensagem: str, posicao: int = 0, sql: str = ""):
        self.mensagem = mensagem
        self.posicao = posicao
        self.sql = sql
        contexto = ""
        if sql:
            inicio = max(0, posicao - 12)
            contexto = " ... " + sql[inicio : posicao + 12].replace("\n", " ")
        super().__init__("%s (posicao %d)%s" % (mensagem, posicao, contexto))


class Token:
    __slots__ = ("tipo", "valor", "posicao")

    def __init__(self, tipo: str, valor: Any, posicao: int):
        self.tipo = tipo
        self.valor = valor
        self.posicao = posicao

    def __repr__(self) -> str:  # pragma: no cover - debug
        return "Token(%s, %r, %d)" % (self.tipo, self.valor, self.posicao)


def tokenizar(sql: str) -> List[Token]:
    tokens = []
    i = 0
    n = len(sql)
    while i < n:
        caractere = sql[i]
        if caractere in " \t\r\n":
            i += 1
            continue
        if sql.startswith("--", i):
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if caractere == "'":
            inicio = i
            i += 1
            pedacos = []
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        pedacos.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                pedacos.append(sql[i])
                i += 1
            else:
                raise ErroSintaxe("string nao terminada", inicio, sql)
            tokens.append(Token("STRING", "".join(pedacos), inicio))
            continue

        if caractere.isdigit() or (caractere == "." and i + 1 < n and sql[i + 1].isdigit()):
            inicio = i
            tem_ponto = False
            while i < n and (sql[i].isdigit() or (sql[i] == "." and not tem_ponto)):
                if sql[i] == ".":
                    tem_ponto = True
                i += 1
            bruto = sql[inicio:i]
            valor = float(bruto) if tem_ponto else int(bruto)
            tokens.append(Token("NUMBER", valor, inicio))
            continue

        if caractere.isalpha() or caractere == "_":
            inicio = i
            while i < n and (sql[i].isalnum() or sql[i] in "_$"):
                i += 1
            palavra = sql[inicio:i]
            tokens.append(Token("WORD", palavra, inicio))
            continue

        if caractere in "(),;*":
            tokens.append(Token("PONT", caractere, i))
            i += 1
            continue

        dois = sql[i : i + 2]
        if dois in ("<=", ">=", "<>", "!="):
            tokens.append(Token("OP", dois, i))
            i += 2
            continue
        if caractere in "=<>":
            tokens.append(Token("OP", caractere, i))
            i += 1
            continue

        raise ErroSintaxe("caractere inesperado %r" % caractere, i, sql)

    tokens.append(Token("EOF", None, n))
    return tokens


class Parser:
    def __init__(self, sql: str):
        self.sql = sql
        self.tokens = tokenizar(sql)
        self.i = 0

    # ------------------------------------------------------------- utilidades

    def atual(self) -> Token:
        return self.tokens[self.i]

    def avancar(self) -> Token:
        token = self.tokens[self.i]
        self.i += 1
        return token

    def olhar(self, deslocamento: int = 0) -> Token:
        posicao = min(self.i + deslocamento, len(self.tokens) - 1)
        return self.tokens[posicao]

    def erro(self, mensagem: str) -> ErroSintaxe:
        return ErroSintaxe(mensagem, self.atual().posicao, self.sql)

    def e_palavra(self, palavra: str) -> bool:
        token = self.atual()
        return token.tipo == "WORD" and token.valor.upper() == palavra

    def aceitar_palavra(self, palavra: str) -> bool:
        if self.e_palavra(palavra):
            self.avancar()
            return True
        return False

    def exigir_palavra(self, palavra: str) -> None:
        if not self.aceitar_palavra(palavra):
            raise self.erro("esperava %s" % palavra)

    def exigir_pont(self, caractere: str) -> None:
        token = self.atual()
        if token.tipo != "PONT" or token.valor != caractere:
            raise self.erro("esperava %r" % caractere)
        self.avancar()

    def identificador(self) -> str:
        token = self.atual()
        if token.tipo != "WORD":
            raise self.erro("esperava um nome")
        self.avancar()
        return token.valor.lower()

    # -------------------------------------------------------------- comandos

    def comando(self) -> Dict:
        token = self.atual()
        if token.tipo != "WORD":
            raise self.erro("esperava um comando (SELECT, INSERT, ...)")
        palavra = token.valor.upper()
        if palavra == "SELECT":
            comando = self.select()
        elif palavra == "INSERT":
            comando = self.insert()
        elif palavra == "UPDATE":
            comando = self.update()
        elif palavra == "DELETE":
            comando = self.delete()
        elif palavra == "CREATE":
            comando = self.create()
        elif palavra == "DROP":
            comando = self.drop()
        else:
            raise self.erro("comando desconhecido: %s" % token.valor)

        while self.atual().tipo == "PONT" and self.atual().valor == ";":
            self.avancar()
        if self.atual().tipo != "EOF":
            raise self.erro("sobrou texto depois do comando")
        return comando

    def select(self) -> Dict:
        self.exigir_palavra("SELECT")
        colunas: List[str] = []
        if self.atual().tipo == "PONT" and self.atual().valor == "*":
            self.avancar()
            colunas = ["*"]
        else:
            colunas.append(self.identificador())
            while self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                colunas.append(self.identificador())

        self.exigir_palavra("FROM")
        tabela = self.identificador()

        onde = None
        if self.aceitar_palavra("WHERE"):
            onde = self.expressao()

        ordem: List[Tuple[str, bool]] = []
        if self.aceitar_palavra("ORDER"):
            self.exigir_palavra("BY")
            while True:
                coluna = self.identificador()
                ascendente = True
                if self.aceitar_palavra("DESC"):
                    ascendente = False
                else:
                    self.aceitar_palavra("ASC")
                ordem.append((coluna, ascendente))
                if self.atual().tipo == "PONT" and self.atual().valor == ",":
                    self.avancar()
                    continue
                break

        limite = None
        offset = 0
        if self.aceitar_palavra("LIMIT"):
            limite = self.numero_inteiro("LIMIT")
        if self.aceitar_palavra("OFFSET"):
            offset = self.numero_inteiro("OFFSET")

        return {
            "tipo": "select",
            "tabela": tabela,
            "colunas": colunas,
            "onde": onde,
            "ordem": ordem,
            "limite": limite,
            "offset": offset,
        }

    def numero_inteiro(self, contexto: str) -> int:
        token = self.atual()
        if token.tipo != "NUMBER" or not isinstance(token.valor, int):
            raise self.erro("%s espera um numero inteiro" % contexto)
        if token.valor < 0:
            raise self.erro("%s nao aceita negativo" % contexto)
        self.avancar()
        return token.valor

    def insert(self) -> Dict:
        self.exigir_palavra("INSERT")
        self.exigir_palavra("INTO")
        tabela = self.identificador()

        colunas: Optional[List[str]] = None
        if self.atual().tipo == "PONT" and self.atual().valor == "(":
            self.avancar()
            colunas = [self.identificador()]
            while self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                colunas.append(self.identificador())
            self.exigir_pont(")")

        self.exigir_palavra("VALUES")
        linhas = []
        while True:
            self.exigir_pont("(")
            valores = [self.valor()]
            while self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                valores.append(self.valor())
            self.exigir_pont(")")
            linhas.append(valores)
            if self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                continue
            break

        return {
            "tipo": "insert",
            "tabela": tabela,
            "colunas": colunas,
            "linhas": linhas,
        }

    def update(self) -> Dict:
        self.exigir_palavra("UPDATE")
        tabela = self.identificador()
        self.exigir_palavra("SET")
        alteracoes = []
        while True:
            coluna = self.identificador()
            token = self.atual()
            if token.tipo != "OP" or token.valor != "=":
                raise self.erro("esperava = depois da coluna")
            self.avancar()
            alteracoes.append((coluna, self.valor()))
            if self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                continue
            break

        onde = None
        if self.aceitar_palavra("WHERE"):
            onde = self.expressao()
        return {"tipo": "update", "tabela": tabela, "sets": alteracoes, "onde": onde}

    def delete(self) -> Dict:
        self.exigir_palavra("DELETE")
        self.exigir_palavra("FROM")
        tabela = self.identificador()
        onde = None
        if self.aceitar_palavra("WHERE"):
            onde = self.expressao()
        return {"tipo": "delete", "tabela": tabela, "onde": onde}

    def create(self) -> Dict:
        self.exigir_palavra("CREATE")
        self.exigir_palavra("TABLE")
        se_nao_existir = False
        if self.aceitar_palavra("IF"):
            self.exigir_palavra("NOT")
            self.exigir_palavra("EXISTS")
            se_nao_existir = True
        tabela = self.identificador()
        self.exigir_pont("(")

        colunas = []
        chave_primaria = None
        while True:
            nome = self.identificador()
            token = self.atual()
            if token.tipo != "WORD" or token.valor.upper() not in TIPOS_SQL:
                raise self.erro("tipo invalido para a coluna %s" % nome)
            tipo_bruto = token.valor.upper()
            self.avancar()
            if tipo_bruto == "VARCHAR" and self.atual().tipo == "PONT" and self.atual().valor == "(":
                self.avancar()
                self.numero_inteiro("VARCHAR")
                self.exigir_pont(")")

            primaria = False
            if self.e_palavra("PRIMARY"):
                self.avancar()
                self.exigir_palavra("KEY")
                primaria = True
                chave_primaria = nome

            colunas.append({"nome": nome, "tipo_bruto": tipo_bruto, "pk": primaria})
            if self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                continue
            break

        self.exigir_pont(")")
        return {
            "tipo": "create",
            "tabela": tabela,
            "colunas": colunas,
            "pk": chave_primaria,
            "se_nao_existir": se_nao_existir,
        }

    def drop(self) -> Dict:
        self.exigir_palavra("DROP")
        self.exigir_palavra("TABLE")
        se_existir = False
        if self.aceitar_palavra("IF"):
            self.exigir_palavra("EXISTS")
            se_existir = True
        return {"tipo": "drop", "tabela": self.identificador(), "se_existir": se_existir}

    # ----------------------------------------------------------- expressoes

    def expressao(self) -> Dict:
        return self.ou()

    def ou(self) -> Dict:
        esquerda = self.e_logico()
        while self.aceitar_palavra("OR"):
            esquerda = {"op": "or", "esquerda": esquerda, "direita": self.e_logico()}
        return esquerda

    def e_logico(self) -> Dict:
        esquerda = self.nao()
        while self.aceitar_palavra("AND"):
            esquerda = {"op": "and", "esquerda": esquerda, "direita": self.nao()}
        return esquerda

    def nao(self) -> Dict:
        if self.aceitar_palavra("NOT"):
            return {"op": "not", "valor": self.nao()}
        return self.comparacao()

    def comparacao(self) -> Dict:
        esquerda = self.primario()

        if self.aceitar_palavra("IS"):
            negado = self.aceitar_palavra("NOT")
            self.exigir_palavra("NULL")
            return {"op": "isnull", "valor": esquerda, "negado": negado}

        if self.aceitar_palavra("LIKE"):
            return {"op": "like", "esquerda": esquerda, "direita": self.primario()}

        if self.aceitar_palavra("IN"):
            self.exigir_pont("(")
            lista = [self.valor()]
            while self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                lista.append(self.valor())
            self.exigir_pont(")")
            return {"op": "in", "esquerda": esquerda, "lista": lista}

        token = self.atual()
        if token.tipo == "OP":
            self.avancar()
            return {
                "op": "cmp",
                "operador": token.valor,
                "esquerda": esquerda,
                "direita": self.primario(),
            }
        return esquerda

    def primario(self) -> Dict:
        token = self.atual()
        if token.tipo == "PONT" and token.valor == "(":
            self.avancar()
            dentro = self.expressao()
            self.exigir_pont(")")
            return dentro
        if token.tipo == "NUMBER":
            self.avancar()
            return {"op": "lit", "valor": token.valor}
        if token.tipo == "STRING":
            self.avancar()
            return {"op": "lit", "valor": token.valor}
        if token.tipo == "WORD":
            palavra = token.valor.upper()
            if palavra == "TRUE":
                self.avancar()
                return {"op": "lit", "valor": True}
            if palavra == "FALSE":
                self.avancar()
                return {"op": "lit", "valor": False}
            if palavra == "NULL":
                self.avancar()
                return {"op": "lit", "valor": None}
            self.avancar()
            return {"op": "col", "nome": token.valor.lower()}
        raise self.erro("esperava valor ou coluna")

    def valor(self) -> Any:
        token = self.atual()
        if token.tipo == "NUMBER":
            self.avancar()
            return token.valor
        if token.tipo == "STRING":
            self.avancar()
            return token.valor
        if token.tipo == "WORD":
            palavra = token.valor.upper()
            if palavra in ("TRUE", "FALSE"):
                self.avancar()
                return palavra == "TRUE"
            if palavra == "NULL":
                self.avancar()
                return None
        raise self.erro("esperava um valor literal")


def dividir_comandos(sql: str) -> List[str]:
    """Separa varios comandos por ';' respeitando strings e comentarios.

    `split(';')` ingenuo quebra em `WHERE nome = 'a;b'`. Aqui o estado de string
    e de comentario e' rastreado caractere por caractere.
    """
    comandos: List[str] = []
    atual: List[str] = []
    dentro_string = False
    dentro_comentario = False
    i = 0
    while i < len(sql):
        caractere = sql[i]
        if dentro_comentario:
            if caractere == "\n":
                dentro_comentario = False
                atual.append(caractere)
            i += 1
            continue
        if dentro_string:
            atual.append(caractere)
            if caractere == "'":
                if i + 1 < len(sql) and sql[i + 1] == "'":
                    atual.append("'")
                    i += 2
                    continue
                dentro_string = False
            i += 1
            continue
        if caractere == "'":
            dentro_string = True
            atual.append(caractere)
            i += 1
            continue
        if caractere == "-" and i + 1 < len(sql) and sql[i + 1] == "-":
            dentro_comentario = True
            i += 2
            continue
        if caractere == ";":
            pedaco = "".join(atual).strip()
            if pedaco:
                comandos.append(pedaco)
            atual = []
            i += 1
            continue
        atual.append(caractere)
        i += 1
    resto = "".join(atual).strip()
    if resto:
        comandos.append(resto)
    return comandos


def parse(sql: str) -> Dict:
    if not sql or not sql.strip():
        raise ErroSintaxe("comando vazio")
    return Parser(sql).comando()
