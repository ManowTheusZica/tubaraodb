"""Benchmark honesto do TubaraoDB contra o sqlite3 da biblioteca padrao.

Mede o que importa em banco de brinquedo: custo por commit (fsync), varredura
sequencial e throughput de insercao. Nao mede indice porque v0.1 nao tem.

    python bench/bench.py            # 2000 linhas, durabilidade ligada
    python bench/bench.py 5000       # mais linhas
    python bench/bench.py 2000 --sem-fsync
"""
from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tubaraodb import Database  # noqa: E402

import sqlite3  # noqa: E402


def cronometrar(funcao):
    inicio = time.perf_counter()
    funcao()
    return (time.perf_counter() - inicio) * 1000


def percentil(valores, p):
    if not valores:
        return 0.0
    ordenados = sorted(valores)
    indice = min(len(ordenados) - 1, int(round((p / 100.0) * (len(ordenados) - 1))))
    return ordenados[indice]


def rodar_tubarao(caminho, n, sincronizar):
    if os.path.exists(caminho):
        os.remove(caminho)
    for sufixo in ("-wal",):
        if os.path.exists(caminho + sufixo):
            os.remove(caminho + sufixo)

    db = Database(caminho, sincronizar=sincronizar)
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT, valor REAL)")

    inicio = time.perf_counter()
    for i in range(n):
        db.execute("INSERT INTO t VALUES (%d, 'nome-%d', %f)" % (i, i, i * 1.5))
    insercao_ms = (time.perf_counter() - inicio) * 1000

    amostras = []
    for i in range(200):
        alvo = i % max(1, n)
        inicio = time.perf_counter()
        linhas = db.execute("SELECT * FROM t WHERE id = %d" % alvo).linhas
        amostras.append((time.perf_counter() - inicio) * 1000)
        assert len(linhas) == 1

    inicio = time.perf_counter()
    faixa = db.execute("SELECT * FROM t WHERE id > %d" % max(0, n - 50)).linhas
    faixa_ms = (time.perf_counter() - inicio) * 1000
    assert len(faixa) == 49

    inicio = time.perf_counter()
    db.execute("UPDATE t SET valor = 0 WHERE id > %d" % (n - 100))
    update_ms = (time.perf_counter() - inicio) * 1000

    inicio = time.perf_counter()
    db.execute("DELETE FROM t WHERE id > %d" % (n - 100))
    delete_ms = (time.perf_counter() - inicio) * 1000

    estatisticas = db.estatisticas()
    db.fechar()

    return {
        "insercao_ms": insercao_ms,
        "insercao_por_s": n / (insercao_ms / 1000.0),
        "ponto_p50": percentil(amostras, 50),
        "ponto_p95": percentil(amostras, 95),
        "faixa_49_ms": faixa_ms,
        "update_100_ms": update_ms,
        "delete_100_ms": delete_ms,
        "bytes": estatisticas["bytes"],
        "paginas": estatisticas["paginas"],
    }


def rodar_sqlite(caminho, n):
    if os.path.exists(caminho):
        os.remove(caminho)
    conexao = sqlite3.connect(caminho)
    conexao.execute("PRAGMA journal_mode=WAL")
    conexao.execute("PRAGMA synchronous=FULL")
    conexao.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, nome TEXT, valor REAL)")

    inicio = time.perf_counter()
    for i in range(n):
        conexao.execute(
            "INSERT INTO t VALUES (?, ?, ?)", (i, "nome-%d" % i, i * 1.5)
        )
        conexao.commit()
    insercao_ms = (time.perf_counter() - inicio) * 1000

    amostras = []
    for i in range(200):
        alvo = i % max(1, n)
        inicio = time.perf_counter()
        linhas = conexao.execute("SELECT * FROM t WHERE id = ?", (alvo,)).fetchall()
        amostras.append((time.perf_counter() - inicio) * 1000)
        assert len(linhas) == 1

    inicio = time.perf_counter()
    faixa = conexao.execute("SELECT * FROM t WHERE id > ?", (max(0, n - 50),)).fetchall()
    faixa_ms = (time.perf_counter() - inicio) * 1000
    assert len(faixa) == 49

    inicio = time.perf_counter()
    conexao.execute("UPDATE t SET valor = 0 WHERE id > ?", (n - 100,))
    conexao.commit()
    update_ms = (time.perf_counter() - inicio) * 1000

    inicio = time.perf_counter()
    conexao.execute("DELETE FROM t WHERE id > ?", (n - 100,))
    conexao.commit()
    delete_ms = (time.perf_counter() - inicio) * 1000

    bytes_arquivo = os.path.getsize(caminho)
    conexao.close()

    return {
        "insercao_ms": insercao_ms,
        "insercao_por_s": n / (insercao_ms / 1000.0),
        "ponto_p50": percentil(amostras, 50),
        "ponto_p95": percentil(amostras, 95),
        "faixa_49_ms": faixa_ms,
        "update_100_ms": update_ms,
        "delete_100_ms": delete_ms,
        "bytes": bytes_arquivo,
        "paginas": None,
    }


def imprimir(nome, dados):
    print("\n== %s ==" % nome)
    print("insercao de %d linhas (1 commit por linha): %.0f ms (%.0f linhas/s)"
          % (N, dados["insercao_ms"], dados["insercao_por_s"]))
    print("busca por id (200x): p50 %.2f ms | p95 %.2f ms" % (dados["ponto_p50"], dados["ponto_p95"]))
    print("range scan de 50 linhas: %.2f ms" % dados["faixa_49_ms"])
    print("update em 100 linhas: %.2f ms" % dados["update_100_ms"])
    print("delete em 100 linhas: %.2f ms" % dados["delete_100_ms"])
    print("arquivo: %.1f KB" % (dados["bytes"] / 1024.0), end="")
    if dados["paginas"]:
        print(" em %d paginas" % dados["paginas"], end="")
    print()


if __name__ == "__main__":
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    sincronizar = "--sem-fsync" not in sys.argv
    pasta = tempfile.mkdtemp(prefix="tubarao-bench-")

    tubarao = rodar_tubarao(os.path.join(pasta, "tubarao.db"), N, sincronizar)
    sqlite_dados = rodar_sqlite(os.path.join(pasta, "sqlite.db"), N)

    from tubaraodb.version import __version__ as versao_tubarao
    imprimir("TubaraoDB %s (fsync=%s)" % (versao_tubarao, sincronizar), tubarao)
    imprimir("sqlite3 (WAL, synchronous=FULL)", sqlite_dados)

    print("\nrazao tubarao/sqlite na insercao: %.1fx mais lento" % (tubarao["insercao_ms"] / sqlite_dados["insercao_ms"]))
    print("razao tubarao/sqlite no ponto:    %.1fx mais lento" % (tubarao["ponto_p50"] / max(0.001, sqlite_dados["ponto_p50"])))
