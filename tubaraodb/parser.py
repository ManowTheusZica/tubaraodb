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
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "INDEX",
    "ON",
    "UNIQUE",
    "JOIN",
    "INNER",
    "LEFT",
    "OUTER",
    "GROUP",
    "HAVING",
    "AS",
    "DISTINCT",
    "COUNT",
    "SUM",
    "AVG",
    "MIN",
    "MAX",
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

        if caractere in "(),;*.":
            tokens.append(Token("PONT", caractere, i))
            i += 1
            continue

        dois = sql[i : i + 2]
        if dois in ("<=", ">=", "<>", "!="):
            tokens.append(Token("OP", dois, i))
            i += 2
            continue
        if caractere in "=<>+-/":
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
        elif palavra == "BEGIN":
            self.avancar()
            self.aceitar_palavra("TRANSACTION")
            comando = {"tipo": "begin"}
        elif palavra == "COMMIT":
            self.avancar()
            self.aceitar_palavra("WORK")
            comando = {"tipo": "commit"}
        elif palavra == "ROLLBACK":
            self.avancar()
            self.aceitar_palavra("WORK")
            comando = {"tipo": "rollback"}
        else:
            raise self.erro("comando desconhecido: %s" % token.valor)

        while self.atual().tipo == "PONT" and self.atual().valor == ";":
            self.avancar()
        if self.atual().tipo != "EOF":
            raise self.erro("sobrou texto depois do comando")
        return comando

    def select(self) -> Dict:
        self.exigir_palavra("SELECT")
        colunas: List[Dict] = []
        if self.atual().tipo == "PONT" and self.atual().valor == "*":
            self.avancar()
            colunas = [{"tipo": "estrela"}]
        else:
            colunas.append(self.item_select())
            while self.atual().tipo == "PONT" and self.atual().valor == ",":
                self.avancar()
                colunas.append(self.item_select())

        self.exigir_palavra("FROM")
        tabela = self.identificador()
        alias = self.alias_opcional()

        joins: List[Dict] = []
        while True:
            if self.aceitar_palavra("JOIN"):
                tipo_juncao = "inner"
            elif self.e_palavra("INNER") and self.olhar(1).tipo == "WORD" and self.olhar(1).valor.upper() == "JOIN":
                self.avancar()
                self.avancar()
                tipo_juncao = "inner"
            elif self.aceitar_palavra("LEFT"):
                self.aceitar_palavra("OUTER")
                self.exigir_palavra("JOIN")
                tipo_juncao = "left"
            else:
                break
            outra = self.identificador()
            alias_outra = self.alias_opcional()
            self.exigir_palavra("ON")
            condicao = self.expressao()
            joins.append(
                {
                    "tipo": tipo_juncao,
                    "tabela": outra,
                    "alias": alias_outra or outra,
                    "condicao": condicao,
                }
            )

        onde = None
        if self.aceitar_palavra("WHERE"):
            onde = self.expressao()

        grupo: List[Any] = []
        if self.aceitar_palavra("GROUP"):
            self.exigir_palavra("BY")
            while True:
                grupo.append(self.item_select())
                if self.atual().tipo == "PONT" and self.atual().valor == ",":
                    self.avancar()
                    continue
                break

        tendo = None
        if self.aceitar_palavra("HAVING"):
            tendo = self.expressao()

        ordem: List[Tuple[str, bool]] = []
        if self.aceitar_palavra("ORDER"):
            self.exigir_palavra("BY")
            while True:
                coluna = self.referencia()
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
            "alias": alias or tabela,
            "colunas": colunas,
            "joins": joins,
            "onde": onde,
            "grupo": grupo,
            "tendo": tendo,
            "ordem": ordem,
            "limite": limite,
            "offset": offset,
        }

    def alias_opcional(self) -> Optional[str]:
        if self.aceitar_palavra("AS"):
            return self.identificador()
        token = self.atual()
        if token.tipo == "WORD" and token.valor.upper() not in PALAVRAS:
            self.avancar()
            return token.valor.lower()
        return None

    def referencia(self) -> str:
        """Nome de coluna, possivelmente qualificado: t.col ou alias.col."""
        primeiro = self.identificador()
        if self.atual().tipo == "PONT" and self.atual().valor == ".":
            self.avancar()
            return primeiro + "." + self.identificador()
        return primeiro

    def item_select(self) -> Dict:
        """Um item da lista do SELECT: coluna, literal, agregado ou expressao simples."""
        token = self.atual()
        if token.tipo == "WORD":
            palavra = token.valor.upper()
            if palavra in ("COUNT", "SUM", "AVG", "MIN", "MAX"):
                self.avancar()
                self.exigir_pont("(")
                distinto = self.aceitar_palavra("DISTINCT")
                if self.atual().tipo == "PONT" and self.atual().valor == "*":
                    self.avancar()
                    argumento = {"op": "estrela"}
                else:
                    argumento = self.primario()
                self.exigir_pont(")")
                item = {
                    "tipo": "agregado",
                    "funcao": palavra.lower(),
                    "argumento": argumento,
                    "distinto": distinto,
                }
                rotulo = self.alias_opcional()
                if rotulo:
                    item["alias"] = rotulo
                return item

        if token.tipo == "NUMBER" or token.tipo == "STRING":
            valor = self.valor()
            item = {"tipo": "literal", "valor": valor}
            rotulo = self.alias_opcional()
            if rotulo:
                item["alias"] = rotulo
            return item

        if token.tipo == "WORD" and token.valor.upper() in ("TRUE", "FALSE", "NULL"):
            valor = self.valor()
            item = {"tipo": "literal", "valor": valor}
            rotulo = self.alias_opcional()
            if rotulo:
                item["alias"] = rotulo
            return item

        referencia = self.referencia()
        item = {"tipo": "coluna", "nome": referencia}
        rotulo = self.alias_opcional()
        if rotulo:
            item["alias"] = rotulo
        return item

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
            alteracoes.append((coluna, self.soma()))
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
        if self.e_palavra("UNIQUE") or self.e_palavra("INDEX"):
            unico = self.aceitar_palavra("UNIQUE")
            self.exigir_palavra("INDEX")
            se_nao_existir = False
            if self.aceitar_palavra("IF"):
                self.exigir_palavra("NOT")
                self.exigir_palavra("EXISTS")
                se_nao_existir = True
            nome = self.identificador()
            self.exigir_palavra("ON")
            tabela = self.identificador()
            self.exigir_pont("(")
            coluna = self.identificador()
            self.exigir_pont(")")
            return {
                "tipo": "create_index",
                "nome": nome,
                "tabela": tabela,
                "coluna": coluna,
                "unico": unico,
                "se_nao_existir": se_nao_existir,
            }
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
        if self.aceitar_palavra("INDEX"):
            se_existir = False
            if self.aceitar_palavra("IF"):
                self.exigir_palavra("EXISTS")
                se_existir = True
            return {"tipo": "drop_index", "nome": self.identificador(), "se_existir": se_existir}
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
        esquerda = self.soma()

        if self.aceitar_palavra("IS"):
            negado = self.aceitar_palavra("NOT")
            self.exigir_palavra("NULL")
            return {"op": "isnull", "valor": esquerda, "negado": negado}

        if self.aceitar_palavra("LIKE"):
            return {"op": "like", "esquerda": esquerda, "direita": self.soma()}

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
                "direita": self.soma(),
            }
        return esquerda

    def soma(self) -> Dict:
        """Adicao e subtracao: valor + 10, salario - desconto."""
        esquerda = self.termo()
        while True:
            token = self.atual()
            if token.tipo == "OP" and token.valor in ("+", "-"):
                self.avancar()
                esquerda = {
                    "op": "add" if token.valor == "+" else "sub",
                    "esquerda": esquerda,
                    "direita": self.termo(),
                }
                continue
            return esquerda

    def termo(self) -> Dict:
        """Multiplicacao e divisao: preco * 1.1, total / 2."""
        esquerda = self.primario()
        while True:
            token = self.atual()
            multiplicacao = token.valor == "*" and token.tipo in ("OP", "PONT")
            divisao = token.tipo == "OP" and token.valor == "/"
            if multiplicacao or divisao:
                self.avancar()
                esquerda = {
                    "op": "mul" if multiplicacao else "div",
                    "esquerda": esquerda,
                    "direita": self.primario(),
                }
                continue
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
        if token.tipo == "WORD" and token.valor.upper() in ("COUNT", "SUM", "AVG", "MIN", "MAX"):
            self.avancar()
            self.exigir_pont("(")
            distinto = self.aceitar_palavra("DISTINCT")
            if self.atual().tipo == "PONT" and self.atual().valor == "*":
                self.avancar()
                argumento = {"op": "estrela"}
            else:
                argumento = self.primario()
            self.exigir_pont(")")
            return {
                "op": "agregado",
                "funcao": token.valor.lower(),
                "argumento": argumento,
                "distinto": distinto,
            }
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
            return {"op": "col", "nome": self.referencia()}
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
