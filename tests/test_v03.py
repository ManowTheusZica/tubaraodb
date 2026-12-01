"""Testes da v0.3: EXPLAIN, UNION, subconsulta, ALTER TABLE, DEFAULT, FK e leitura concorrente."""
import multiprocessing as mp
import os

import pytest

from tubaraodb.engine import Database, ErroSQL


def _db(tmp_path, nome="v3.db", **kwargs):
    return Database(tmp_path / nome, **kwargs)


def _base(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE depto (id INT PRIMARY KEY, nome TEXT)")
    db.execute(
        "CREATE TABLE func (id INT PRIMARY KEY, nome TEXT, depto_id INT, "
        "salario REAL DEFAULT 1000.0, FOREIGN KEY (depto_id) REFERENCES depto (id))"
    )
    db.execute("INSERT INTO depto VALUES (1, 'TI'), (2, 'RH'), (3, 'Vazio')")
    db.execute("INSERT INTO func (id, nome, depto_id) VALUES (1, 'Ana', 1), (2, 'Bruno', 1), (3, 'Carla', 2)")
    return db


# ------------------------------------------------------------------ EXPLAIN


def test_explain_mostra_indice(tmp_path):
    db = _base(tmp_path)
    plano = db.execute("EXPLAIN SELECT * FROM func WHERE id = 2").linhas
    assert plano[0]["acesso"] == "INDEX SEEK"
    assert plano[0]["indice"] == "pk_id"
    assert plano[0]["linhas"] == 3
    db.fechar()


def test_explain_sem_predicado_varre(tmp_path):
    db = _base(tmp_path)
    plano = db.execute("EXPLAIN SELECT * FROM func").linhas
    assert plano[0]["acesso"] == "SCAN"
    assert plano[0]["indice"] is None
    db.fechar()


# ------------------------------------------------------------------- UNION


def test_union_remove_repetido(tmp_path):
    db = _base(tmp_path)
    linhas = db.execute("SELECT nome FROM depto UNION SELECT nome FROM func").linhas
    nomes = [linha["nome"] for linha in linhas]
    assert sorted(nomes) == ["Ana", "Bruno", "Carla", "RH", "TI", "Vazio"]
    db.fechar()


def test_union_all_mantem_repetido(tmp_path):
    db = _base(tmp_path)
    db.execute("INSERT INTO depto VALUES (9, 'Ana')")
    linhas = db.execute("SELECT nome FROM depto UNION ALL SELECT nome FROM func").linhas
    assert [linha["nome"] for linha in linhas].count("Ana") == 2
    db.fechar()


def test_union_exige_mesmo_numero_de_colunas(tmp_path):
    db = _base(tmp_path)
    with pytest.raises(ErroSQL):
        db.execute("SELECT nome FROM depto UNION SELECT id, nome FROM func")
    db.fechar()


# -------------------------------------------------------------- SUBCONSULTA


def test_in_com_subconsulta(tmp_path):
    db = _base(tmp_path)
    linhas = db.execute(
        "SELECT nome FROM func WHERE depto_id IN (SELECT id FROM depto WHERE nome = 'TI')"
    ).linhas
    assert sorted(linha["nome"] for linha in linhas) == ["Ana", "Bruno"]
    db.fechar()


def test_not_in_com_subconsulta(tmp_path):
    db = _base(tmp_path)
    linhas = db.execute("SELECT nome FROM depto WHERE id NOT IN (SELECT depto_id FROM func)").linhas
    assert [linha["nome"] for linha in linhas] == ["Vazio"]
    db.fechar()


def test_subconsulta_escalar(tmp_path):
    db = _base(tmp_path)
    linha = db.execute("SELECT nome, (SELECT COUNT(*) FROM func) AS total FROM func WHERE id = 1").linhas[0]
    assert linha["total"] == 3
    db.fechar()


def test_exists_correlacionado(tmp_path):
    db = _base(tmp_path)
    linhas = db.execute(
        "SELECT nome FROM depto d WHERE EXISTS (SELECT 1 FROM func f WHERE f.depto_id = d.id)"
    ).linhas
    assert sorted(linha["nome"] for linha in linhas) == ["RH", "TI"]
    db.fechar()


def test_not_exists_correlacionado(tmp_path):
    db = _base(tmp_path)
    linhas = db.execute(
        "SELECT nome FROM depto d WHERE NOT EXISTS (SELECT 1 FROM func f WHERE f.depto_id = d.id)"
    ).linhas
    assert [linha["nome"] for linha in linhas] == ["Vazio"]
    db.fechar()


# ----------------------------------------------------------- DEFAULT / NOT NULL


def test_default_preenche_coluna_ausente(tmp_path):
    db = _base(tmp_path)
    linha = db.execute("SELECT salario FROM func WHERE id = 1").linhas[0]
    assert linha["salario"] == 1000.0
    db.fechar()


def test_not_null_barra_insert(tmp_path):
    db = _db(tmp_path, "nn.db")
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT NOT NULL)")
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO t (id) VALUES (1)")
    db.fechar()


# ------------------------------------------------------------- ALTER TABLE


def test_alter_add_column_com_default(tmp_path):
    db = _base(tmp_path)
    db.execute("ALTER TABLE func ADD COLUMN nivel INT DEFAULT 7")
    linhas = db.execute("SELECT id, nivel FROM func").linhas
    assert all(linha["nivel"] == 7 for linha in linhas)
    db.execute("INSERT INTO func (id, nome) VALUES (9, 'Novo')")
    assert db.execute("SELECT nivel FROM func WHERE id = 9").linhas[0]["nivel"] == 7
    db.fechar()

    outra = _db(tmp_path)
    assert outra.execute("SELECT nivel FROM func WHERE id = 9").linhas[0]["nivel"] == 7
    outra.fechar()


def test_alter_rename_column_mantem_indice(tmp_path):
    db = _base(tmp_path)
    db.execute("ALTER TABLE func RENAME COLUMN nome TO nome_completo")
    assert db.execute("SELECT nome_completo FROM func WHERE id = 2").linhas[0]["nome_completo"] == "Bruno"
    db.fechar()


def test_alter_drop_column(tmp_path):
    db = _base(tmp_path)
    db.execute("ALTER TABLE func DROP COLUMN salario")
    colunas = [coluna["nome"] for coluna in db.schema("func")["colunas"]]
    assert "salario" not in colunas
    db.fechar()


def test_alter_rename_tabela(tmp_path):
    db = _base(tmp_path)
    db.execute("ALTER TABLE func RENAME TO pessoas")
    assert "pessoas" in db.tabelas() and "func" not in db.tabelas()
    assert len(db.execute("SELECT * FROM pessoas").linhas) == 3
    db.fechar()


# ---------------------------------------------------------- CHAVE ESTRANGEIRA


def test_fk_barra_filho_orfao(tmp_path):
    db = _base(tmp_path)
    with pytest.raises(ErroSQL, match="chave estrangeira"):
        db.execute("INSERT INTO func (id, nome, depto_id) VALUES (10, 'X', 99)")
    db.fechar()


def test_fk_barra_delete_do_pai(tmp_path):
    db = _base(tmp_path)
    with pytest.raises(ErroSQL, match="chave estrangeira"):
        db.execute("DELETE FROM depto WHERE id = 1")
    db.execute("DELETE FROM depto WHERE id = 3")
    assert len(db.execute("SELECT * FROM depto").linhas) == 2
    db.fechar()


# ------------------------------------------------------ LEITURA CONCORRENTE


def _ler(caminho, fila):
    banco = Database(caminho, somente_leitura=True)
    fila.put(len(banco.execute("SELECT * FROM t").linhas))
    banco.fechar()


def test_varios_leitores_ao_mesmo_tempo(tmp_path):
    caminho = str(tmp_path / "conc.db")
    banco = Database(caminho)
    banco.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
    for i in range(1, 51):
        banco.execute("INSERT INTO t VALUES (%d, 'n%d')" % (i, i))
    banco.fechar()

    fila = mp.Queue()
    processos = [mp.Process(target=_ler, args=(caminho, fila)) for _ in range(4)]
    for processo in processos:
        processo.start()
    for processo in processos:
        processo.join()
    assert [fila.get() for _ in processos] == [50, 50, 50, 50]


def test_somente_leitura_recusa_escrita(tmp_path):
    caminho = str(tmp_path / "ro.db")
    banco = Database(caminho)
    banco.execute("CREATE TABLE t (id INT PRIMARY KEY)")
    banco.fechar()
    leitor = Database(caminho, somente_leitura=True)
    with pytest.raises(ErroSQL, match="somente leitura"):
        leitor.execute("INSERT INTO t VALUES (1)")
    leitor.fechar()
