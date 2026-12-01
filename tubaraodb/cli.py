"""REPL do TubaraoDB.

    python -m tubaraodb banco.db

Comandos que comecam com ponto:

    .help          ajuda
    .tables        lista tabelas
    .schema t      colunas, tipos e chave primaria
    .stats         tamanho do arquivo, paginas, WAL, linhas por tabela
    .check         verifica checksum de todas as paginas
    .read arq.sql  executa um arquivo (uma instrucao por linha ou terminadas em ;)
    .quit          sai
"""
from __future__ import annotations

import sys
from typing import List, Optional

from .engine import Database, ErroSQL
from .parser import ErroSintaxe

LARGURA_MAX = 40


def formatar_tabela(colunas: List[str], linhas: List[dict]) -> str:
    if not colunas:
        return "(sem colunas)"
    celulas = []
    for linha in linhas:
        celulas.append([_texto(linha.get(coluna)) for coluna in colunas])
    larguras = [min(len(coluna), LARGURA_MAX) for coluna in colunas]
    for linha in celulas:
        for indice, valor in enumerate(linha):
            larguras[indice] = min(max(larguras[indice], len(valor)), LARGURA_MAX)

    def linha_formatada(valores: List[str]) -> str:
        pedacos = []
        for indice, valor in enumerate(valores):
            if len(valor) > LARGURA_MAX:
                valor = valor[: LARGURA_MAX - 1] + "…"
            pedacos.append(valor.ljust(larguras[indice]))
        return " | ".join(pedacos)

    saida = [linha_formatada(colunas)]
    saida.append("-+-".join("-" * largura for largura in larguras))
    for linha in celulas:
        saida.append(linha_formatada(linha))
    return "\n".join(saida)


def _texto(valor) -> str:
    if valor is None:
        return "NULL"
    if isinstance(valor, bool):
        return "true" if valor else "false"
    return str(valor)


def _executar(db: Database, sql: str) -> None:
    try:
        resultado = db.execute(sql)
    except (ErroSQL, ErroSintaxe) as exc:
        print("erro: %s" % exc)
        return
    if resultado.colunas:
        print(formatar_tabela(resultado.colunas, resultado.linhas))
        print(
            "%d linha(s) em %.2f ms"
            % (len(resultado.linhas), resultado.duracao_ms)
        )
    else:
        print("%s (%.2f ms)" % (resultado.mensagem, resultado.duracao_ms))


def _comando(db: Database, linha: str) -> bool:
    partes = linha.strip().split()
    comando = partes[0].lower() if partes else ""
    if comando in (".quit", ".exit", ".sair"):
        return False
    if comando == ".help":
        print(__doc__)
    elif comando == ".tables":
        tabelas = db.tabelas()
        print("\n".join(tabelas) if tabelas else "(banco vazio)")
    elif comando == ".schema":
        if len(partes) < 2:
            print("uso: .schema nome_da_tabela")
        else:
            try:
                schema = db.schema(partes[1])
            except ErroSQL as exc:
                print("erro: %s" % exc)
            else:
                print("tabela %s (%d linhas)" % (schema["tabela"], schema["linhas"]))
                for coluna in schema["colunas"]:
                    marca = " PRIMARY KEY" if coluna.get("pk") else ""
                    print("  %-16s %s%s" % (coluna["nome"], coluna["tipo"], marca))
    elif comando == ".stats":
        for chave, valor in db.estatisticas().items():
            print("%-26s %s" % (chave, valor))
    elif comando == ".check":
        print(db.verificar())
    elif comando == ".read":
        if len(partes) < 2:
            print("uso: .read arquivo.sql")
        else:
            with open(partes[1], "r", encoding="utf-8") as arquivo:
                buffer = ""
                for linha_arquivo in arquivo:
                    buffer += linha_arquivo
                    if ";" in linha_arquivo:
                        _executar(db, buffer)
                        buffer = ""
                if buffer.strip():
                    _executar(db, buffer)
    else:
        print("comando desconhecido: %s (use .help)" % comando)
    return True


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    caminho = argv[0] if argv else "tubarao.db"

    db = Database(caminho)
    if db.paginas_recuperadas:
        print("[recuperacao] %d pagina(s) reaplicadas do WAL" % db.paginas_recuperadas)
    print("TubaraoDB 0.1.0 - %s" % caminho)
    print("digite .help para os comandos; SQL termina com ;")
    buffer = ""
    try:
        while True:
            try:
                linha = input("tubarao> " if not buffer else "      -> ")
            except EOFError:
                print()
                break
            if not buffer and linha.strip().startswith("."):
                if not _comando(db, linha):
                    break
                continue
            if not linha.strip() and not buffer:
                continue
            buffer += linha + "\n"
            if ";" in linha:
                for pedaco in buffer.split(";"):
                    if pedaco.strip():
                        _executar(db, pedaco)
                buffer = ""
    except KeyboardInterrupt:
        print()
    finally:
        db.fechar()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
