"""Testes da v0.4: catalogo multi-pagina, ORDER BY na uniao, funcoes de janela,
indice TRIGRAM, snapshot de leitura e VACUUM."""
import os

import pytest

from tubaraodb.engine import Database, ErroSQL


def _db(tmp_path, nome="v4.db", **kwargs):
    return Database(tmp_path / nome, **kwargs)


# --------------------------------------------------------------- CATALOGO


def test_catalogo_maior_que_uma_pagina(tmp_path):
    db = _db(tmp_path)
    db.execute("BEGIN")
    for i in range(120):
        db.execute(
            "CREATE TABLE tabela_de_nome_bem_longo_%03d (id INT PRIMARY KEY, nome TEXT, valor REAL, ativo BOOL)" % i
        )
    db.execute("COMMIT")
    assert len(db.catalogo.paginas_extras) > 1
    db.fechar()

    outra = _db(tmp_path)
    assert len(outra.tabelas()) == 120
    assert [c["nome"] for c in outra.schema("tabela_de_nome_bem_longo_119")["colunas"]] == [
        "id",
        "nome",
        "valor",
        "ativo",
    ]
    outra.execute("INSERT INTO tabela_de_nome_bem_longo_119 VALUES (1, 'x', 2.5, true)")
    assert outra.execute("SELECT * FROM tabela_de_nome_bem_longo_119").linhas[0]["nome"] == "x"
    outra.fechar()


# ------------------------------------------------------------ UNION + ORDEM


def test_union_order_by_e_limit_globais(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, n TEXT)")
    db.execute("CREATE TABLE b (id INT PRIMARY KEY, n TEXT)")
    db.execute("INSERT INTO a VALUES (1, 'c'), (2, 'a')")
    db.execute("INSERT INTO b VALUES (1, 'b'), (2, 'z')")
    linhas = db.execute("SELECT n FROM a UNION ALL SELECT n FROM b ORDER BY n DESC LIMIT 3").linhas
    assert [linha["n"] for linha in linhas] == ["z", "c", "b"]
    db.fechar()


def test_union_order_by_local_continua_valendo(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, n TEXT)")
    db.execute("INSERT INTO a VALUES (1, 'c'), (2, 'a')")
    assert [linha["n"] for linha in db.execute("SELECT n FROM a ORDER BY n DESC").linhas] == ["c", "a"]
    db.fechar()


# ------------------------------------------------------- FUNCOES DE JANELA


def _vendas(db):
    db.execute("CREATE TABLE v (id INT PRIMARY KEY, depto TEXT, valor INT)")
    db.execute(
        "INSERT INTO v VALUES (1, 'a', 10), (2, 'a', 20), (3, 'a', 30), (4, 'b', 5), (5, 'b', 7)"
    )


def test_row_number_e_particao(tmp_path):
    db = _db(tmp_path)
    _vendas(db)
    linhas = db.execute(
        "SELECT id, ROW_NUMBER() OVER (PARTITION BY depto ORDER BY valor) AS pos FROM v"
    ).linhas
    assert linhas == [
        {"id": 1, "pos": 1},
        {"id": 2, "pos": 2},
        {"id": 3, "pos": 3},
        {"id": 4, "pos": 1},
        {"id": 5, "pos": 2},
    ]
    db.fechar()


def test_rank_e_dense_rank_com_empate(tmp_path):
    db = _db(tmp_path)
    _vendas(db)
    db.execute("INSERT INTO v VALUES (6, 'a', 30)")
    linhas = db.execute(
        "SELECT id, RANK() OVER (ORDER BY valor DESC) AS r, DENSE_RANK() OVER (ORDER BY valor DESC) AS d FROM v"
    ).linhas
    por_id = {linha["id"]: (linha["r"], linha["d"]) for linha in linhas}
    assert por_id[3] == (1, 1)
    assert por_id[6] == (1, 1)
    assert por_id[2] == (3, 2)
    db.fechar()


def test_lag_e_lead(tmp_path):
    db = _db(tmp_path)
    _vendas(db)
    linhas = db.execute(
        "SELECT id, LAG(valor) OVER (PARTITION BY depto ORDER BY valor) AS antes, "
        "LEAD(valor) OVER (PARTITION BY depto ORDER BY valor) AS depois FROM v"
    ).linhas
    por_id = {linha["id"]: (linha["antes"], linha["depois"]) for linha in linhas}
    assert por_id[1] == (None, 20)
    assert por_id[2] == (10, 30)
    assert por_id[3] == (20, None)
    db.fechar()


def test_agregado_com_over(tmp_path):
    db = _db(tmp_path)
    _vendas(db)
    linhas = db.execute(
        "SELECT id, SUM(valor) OVER (PARTITION BY depto ORDER BY valor) AS acumulado, "
        "COUNT(*) OVER (PARTITION BY depto) AS qtd FROM v"
    ).linhas
    por_id = {linha["id"]: (linha["acumulado"], linha["qtd"]) for linha in linhas}
    assert por_id[1] == (10, 3)
    assert por_id[2] == (30, 3)
    assert por_id[3] == (60, 3)
    assert por_id[4] == (5, 2)
    db.fechar()


# ------------------------------------------------------------- TRIGRAM


def test_indice_trigram_acha_no_meio(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE p (id INT PRIMARY KEY, nome TEXT)")
    for indice, nome in enumerate(["banana", "ABACAXI", "Ananindeua", "xyz"], start=1):
        db.execute("INSERT INTO p VALUES (%d, '%s')" % (indice, nome))
    db.execute("CREATE INDEX ix_tri ON p USING TRIGRAM (nome)")

    assert [linha["nome"] for linha in db.execute("SELECT nome FROM p WHERE nome LIKE '%nan%'").linhas] == [
        "banana",
        "Ananindeua",
    ]
    # LIKE e' sem caixa; o indice guarda trigrama em minusculo
    assert [linha["nome"] for linha in db.execute("SELECT nome FROM p WHERE nome LIKE '%ABA%'").linhas] == [
        "ABACAXI"
    ]
    plano = db.execute("EXPLAIN SELECT nome FROM p WHERE nome LIKE '%ABA%'").linhas[0]
    assert plano["indice"] == "ix_tri"
    assert "trigrama" in plano["detalhe"]
    db.fechar()


def test_trigram_so_em_texto(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE p (id INT PRIMARY KEY, n INT)")
    with pytest.raises(ErroSQL):
        db.execute("CREATE INDEX ix ON p USING TRIGRAM (n)")
    db.fechar()


def test_trigram_mantido_no_update_e_delete(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE p (id INT PRIMARY KEY, nome TEXT)")
    db.execute("INSERT INTO p VALUES (1, 'banana'), (2, 'abacaxi')")
    db.execute("CREATE INDEX ix_tri ON p USING TRIGRAM (nome)")
    db.execute("UPDATE p SET nome = 'morango' WHERE id = 1")
    assert db.execute("SELECT nome FROM p WHERE nome LIKE '%rang%'").linhas == [{"nome": "morango"}]
    assert db.execute("SELECT nome FROM p WHERE nome LIKE '%banan%'").linhas == []
    db.execute("DELETE FROM p WHERE id = 2")
    assert db.execute("SELECT nome FROM p WHERE nome LIKE '%bacax%'").linhas == []
    db.fechar()


# -------------------------------------------------------------- SNAPSHOT


def test_snapshot_congela_leitura(tmp_path):
    caminho = str(tmp_path / "snap.db")
    banco = Database(caminho)
    banco.execute("CREATE TABLE t (id INT PRIMARY KEY, n INT)")
    for i in range(1, 6):
        banco.execute("INSERT INTO t VALUES (%d, %d)" % (i, i * 10))
    banco.execute("BEGIN SNAPSHOT")
    assert banco.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 5}]

    # escritor concorrente NAO e' bloqueado: o snapshot e' otimista (LSN)
    escritor = Database(caminho)
    escritor.execute("INSERT INTO t VALUES (6, 60)")
    assert escritor.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 6}]
    # o snapshot continua vendo o retrato do inicio
    assert banco.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 5}]
    banco.execute("ROLLBACK")
    banco.fechar()
    assert escritor.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 6}]
    escritor.fechar()


def test_snapshot_barra_escrita(tmp_path):
    db = _db(tmp_path, "snap2.db")
    db.execute("CREATE TABLE t (id INT PRIMARY KEY)")
    db.execute("BEGIN SNAPSHOT")
    with pytest.raises(ErroSQL, match="somente SELECT"):
        db.execute("INSERT INTO t VALUES (1)")
    db.execute("COMMIT")
    db.execute("INSERT INTO t VALUES (1)")
    db.fechar()


# ---------------------------------------------------------------- VACUUM


def test_vacuum_devolve_paginas(tmp_path):
    db = _db(tmp_path, "vac.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, n TEXT)")
    db.execute("CREATE INDEX ix_n ON a (n)")
    for i in range(200):
        db.execute("INSERT INTO a VALUES (%d, 'nome%d')" % (i, i))
    antes = db.pager.n_paginas
    db.execute("DELETE FROM a WHERE id < 160")
    db.execute("VACUUM")
    depois = db.pager.n_paginas
    assert depois < antes
    assert db.execute("SELECT COUNT(*) AS q FROM a").linhas == [{"q": 40}]
    assert db.execute("SELECT n FROM a WHERE n = 'nome195'").linhas == [{"n": "nome195"}]
    db.fechar()

    outra = _db(tmp_path, "vac.db")
    assert outra.execute("SELECT COUNT(*) AS q FROM a").linhas == [{"q": 40}]
    outra.fechar()
