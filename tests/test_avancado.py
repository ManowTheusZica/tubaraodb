"""Testes das seis capacidades que antes eram limitacao declarada."""
import pytest

from tubaraodb.engine import Database, ErroSQL


def _db(tmp_path, nome="av.db"):
    return Database(tmp_path / nome)


def test_begin_commit_persiste(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
    db.execute("BEGIN")
    db.execute("INSERT INTO t VALUES (1, 'Ana')")
    db.execute("INSERT INTO t VALUES (2, 'Bruno')")
    assert db.em_transacao is True
    db.execute("COMMIT")
    assert db.em_transacao is False
    assert len(db.execute("SELECT * FROM t").linhas) == 2
    db.fechar()

    outra = _db(tmp_path)
    assert len(outra.execute("SELECT * FROM t").linhas) == 2
    outra.fechar()


def test_rollback_desfaz_tudo(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
    db.execute("INSERT INTO t VALUES (1, 'fica')")
    db.execute("BEGIN")
    db.execute("INSERT INTO t VALUES (2, 'some')")
    db.execute("UPDATE t SET nome = 'mudou' WHERE id = 1")
    db.execute("ROLLBACK")
    linhas = db.execute("SELECT * FROM t").linhas
    assert linhas == [{"id": 1, "nome": "fica"}]
    # e o banco continua utilizavel depois do rollback
    db.execute("INSERT INTO t VALUES (3, 'depois')")
    assert len(db.execute("SELECT * FROM t").linhas) == 2
    db.fechar()


def test_rollback_desfaz_tabela_criada_na_transacao(tmp_path):
    db = _db(tmp_path)
    db.execute("BEGIN")
    db.execute("CREATE TABLE nova (id INT PRIMARY KEY)")
    db.execute("INSERT INTO nova VALUES (1)")
    db.execute("ROLLBACK")
    assert db.tabelas() == []
    db.fechar()


def test_commit_sem_begin_e_erro(tmp_path):
    db = _db(tmp_path)
    with pytest.raises(ErroSQL):
        db.execute("COMMIT")
    with pytest.raises(ErroSQL):
        db.execute("ROLLBACK")
    db.fechar()


def test_begin_duplicado_e_erro(tmp_path):
    db = _db(tmp_path)
    db.execute("BEGIN")
    with pytest.raises(ErroSQL):
        db.execute("BEGIN")
    db.execute("ROLLBACK")
    db.fechar()


def test_indice_secundario_acelera_e_nao_perde_linha(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE clientes (id INT PRIMARY KEY, email TEXT, cidade TEXT)")
    for i in range(200):
        db.execute("INSERT INTO clientes VALUES (%d, 'c%d@x.com', 'cidade%d')" % (i, i, i % 7))

    db.execute("CREATE INDEX ix_email ON clientes (email)")
    assert db.schema("clientes")["indices"]

    achado = db.execute("SELECT id FROM clientes WHERE email = 'c42@x.com'").linhas
    assert achado == [{"id": 42}]
    assert db.execute("SELECT id FROM clientes WHERE email = 'nao@existe.com'").linhas == []

    db.execute("CREATE INDEX ix_cidade ON clientes (cidade)")
    grupo = db.execute("SELECT id FROM clientes WHERE cidade = 'cidade3'").linhas
    assert len(grupo) == 29  # 200/7 arredondado

    # update move a linha de valor no indice
    db.execute("UPDATE clientes SET email = 'novo@x.com' WHERE id = 42")
    assert db.execute("SELECT id FROM clientes WHERE email = 'c42@x.com'").linhas == []
    assert db.execute("SELECT id FROM clientes WHERE email = 'novo@x.com'").linhas == [{"id": 42}]

    # delete remove do indice
    db.execute("DELETE FROM clientes WHERE id = 42")
    assert db.execute("SELECT id FROM clientes WHERE email = 'novo@x.com'").linhas == []
    db.fechar()


def test_indice_unico_rejeita_repetido(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE u (id INT PRIMARY KEY, email TEXT)")
    db.execute("CREATE UNIQUE INDEX ix_u ON u (email)")
    db.execute("INSERT INTO u VALUES (1, 'a@x.com')")
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO u VALUES (2, 'a@x.com')")
    db.execute("INSERT INTO u VALUES (3, 'b@x.com')")
    with pytest.raises(ErroSQL):
        db.execute("UPDATE u SET email = 'b@x.com' WHERE id = 1")
    db.fechar()


def test_indice_criado_depois_ve_dados_antigos(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE p (id INT PRIMARY KEY, nome TEXT)")
    db.execute("INSERT INTO p VALUES (1, 'ana'), (2, 'bia'), (3, 'ana')")
    db.execute("CREATE INDEX ix_nome ON p (nome)")
    assert len(db.execute("SELECT id FROM p WHERE nome = 'ana'").linhas) == 2
    db.fechar()


def test_drop_index(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE d (id INT PRIMARY KEY, nome TEXT)")
    db.execute("CREATE INDEX ix_d ON d (nome)")
    db.execute("DROP INDEX ix_d")
    assert [i["nome"] for i in db.schema("d")["indices"]] == ["pk_id"]
    with pytest.raises(ErroSQL):
        db.execute("DROP INDEX ix_d")
    db.execute("DROP INDEX IF EXISTS ix_d")
    db.fechar()


def test_group_by_com_agregados(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE vendas (id INT PRIMARY KEY, depto TEXT, valor REAL)")
    db.execute(
        "INSERT INTO vendas VALUES (1, 'a', 10), (2, 'a', 30), (3, 'b', 5), (4, 'b', 15), (5, 'c', 7)"
    )
    resultado = db.execute(
        "SELECT depto, COUNT(*) AS n, SUM(valor) AS total FROM vendas GROUP BY depto ORDER BY depto"
    )
    assert resultado.colunas == ["depto", "n", "total"]
    assert resultado.linhas == [
        {"depto": "a", "n": 2, "total": 40.0},
        {"depto": "b", "n": 2, "total": 20.0},
        {"depto": "c", "n": 1, "total": 7.0},
    ]
    db.fechar()


def test_agregados_sem_group_by(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE n (id INT PRIMARY KEY, v REAL)")
    db.execute("INSERT INTO n VALUES (1, 2), (2, 4), (3, NULL)")
    linha = db.execute("SELECT COUNT(*) AS q, SUM(v) AS s, AVG(v) AS m, MIN(v) AS mi, MAX(v) AS ma FROM n").linhas[0]
    assert linha == {"q": 3, "s": 6.0, "m": 3.0, "mi": 2.0, "ma": 4.0}
    db.fechar()


def test_agregado_em_tabela_vazia(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE v (id INT PRIMARY KEY, x REAL)")
    linha = db.execute("SELECT COUNT(*) AS q, SUM(x) AS s FROM v").linhas[0]
    assert linha == {"q": 0, "s": None}
    db.fechar()


def test_having_filtra_grupo(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE h (id INT PRIMARY KEY, g TEXT)")
    for i in range(10):
        db.execute("INSERT INTO h VALUES (%d, 'g%d')" % (i, i % 3))
    linhas = db.execute(
        "SELECT g, COUNT(*) AS n FROM h GROUP BY g HAVING COUNT(*) > 3 ORDER BY n DESC"
    ).linhas
    assert linhas[0]["g"] == "g0"
    assert linhas[0]["n"] == 4
    assert all(item["n"] > 3 for item in linhas)
    db.fechar()


def test_join_inner(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE depto (id INT PRIMARY KEY, nome TEXT)")
    db.execute("CREATE TABLE func (id INT PRIMARY KEY, nome TEXT, depto_id INT)")
    db.execute("INSERT INTO depto VALUES (1, 'TI'), (2, 'RH')")
    db.execute("INSERT INTO func VALUES (1, 'Ana', 1), (2, 'Bruno', 2), (3, 'Caio', 9)")
    linhas = db.execute(
        "SELECT func.nome, depto.nome AS area FROM func JOIN depto ON func.depto_id = depto.id "
        "ORDER BY func.nome"
    ).linhas
    assert linhas == [{"func.nome": "Ana", "area": "TI"}, {"func.nome": "Bruno", "area": "RH"}]
    db.fechar()


def test_join_left(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    db.execute("CREATE TABLE b (id INT PRIMARY KEY, a_id INT, tag TEXT)")
    db.execute("INSERT INTO a VALUES (1, 'um'), (2, 'dois')")
    db.execute("INSERT INTO b VALUES (10, 1, 'x')")
    linhas = db.execute("SELECT a.nome, b.tag FROM a LEFT JOIN b ON a.id = b.a_id ORDER BY a.nome").linhas
    assert linhas == [{"a.nome": "dois", "b.tag": None}, {"a.nome": "um", "b.tag": "x"}]
    db.fechar()


def test_join_com_agregado(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE d (id INT PRIMARY KEY, nome TEXT)")
    db.execute("CREATE TABLE f (id INT PRIMARY KEY, d_id INT, salario REAL)")
    db.execute("INSERT INTO d VALUES (1, 'TI'), (2, 'RH')")
    db.execute("INSERT INTO f VALUES (1, 1, 100), (2, 1, 200), (3, 2, 50)")
    linhas = db.execute(
        "SELECT d.nome AS area, COUNT(*) AS q, SUM(f.salario) AS total "
        "FROM f JOIN d ON f.d_id = d.id GROUP BY d.nome ORDER BY area"
    ).linhas
    assert linhas == [
        {"area": "RH", "q": 1, "total": 50.0},
        {"area": "TI", "q": 2, "total": 300.0},
    ]
    db.fechar()


def test_like_ignora_maiuscula(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE p (id INT PRIMARY KEY, nome TEXT)")
    db.execute("INSERT INTO p VALUES (1, 'Ana'), (2, 'ana'), (3, 'Bia')")
    assert len(db.execute("SELECT * FROM p WHERE nome LIKE 'ANA'").linhas) == 2
    assert len(db.execute("SELECT * FROM p WHERE nome LIKE 'a%'").linhas) == 2
    assert len(db.execute("SELECT * FROM p WHERE nome LIKE '_ia'").linhas) == 1
    db.fechar()


def test_like_com_prefixo_usa_indice(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE q (id INT PRIMARY KEY, nome TEXT)")
    for i in range(60):
        db.execute("INSERT INTO q VALUES (%d, 'nome%d')" % (i, i))
    db.execute("CREATE INDEX ix_q ON q (nome)")
    linhas = db.execute("SELECT id FROM q WHERE nome LIKE 'nome1%'").linhas
    assert len(linhas) == 11  # nome1, nome10..nome19
    db.fechar()


def test_segundo_processo_nao_abre_o_mesmo_arquivo(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE x (id INT PRIMARY KEY)")
    with pytest.raises(ErroSQL):
        Database(tmp_path / "av.db")
    db.fechar()
    outro = Database(tmp_path / "av.db")
    outro.fechar()


def test_distinct_no_agregado(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE z (id INT PRIMARY KEY, v TEXT)")
    db.execute("INSERT INTO z VALUES (1, 'a'), (2, 'a'), (3, 'b')")
    linha = db.execute("SELECT COUNT(DISTINCT v) AS q FROM z").linhas[0]
    assert linha == {"q": 2}
    db.fechar()


def test_aritmetica_no_set_e_no_where(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE c (id INT PRIMARY KEY, preco REAL, qtd INT)")
    db.execute("INSERT INTO c VALUES (1, 10.0, 2), (2, 5.0, 3)")
    db.execute("UPDATE c SET preco = preco * 1.5, qtd = qtd + 1 WHERE id = 1")
    linha = db.execute("SELECT preco, qtd FROM c WHERE id = 1").linhas[0]
    assert linha == {"preco": 15.0, "qtd": 3}
    # expressao no WHERE
    assert len(db.execute("SELECT * FROM c WHERE preco * qtd > 20").linhas) == 1
    db.fechar()
