"""Testes da v0.5: free list no DROP, ALTER TABLE incremental, snapshot sem bloquear escritor."""
import os

import pytest

from tubaraodb.engine import Database, ErroSQL


def _db(tmp_path, nome="v5.db", **kwargs):
    return Database(tmp_path / nome, **kwargs)


def _popular(db, tabela="a", total=200):
    db.execute("BEGIN")
    for i in range(total):
        db.execute("INSERT INTO %s VALUES (%d, 'nome%d')" % (tabela, i, i))
    db.execute("COMMIT")


# ---------------------------------------------------------------- FREE LIST


def test_drop_devolve_paginas_para_a_lista_livre(tmp_path):
    db = _db(tmp_path)
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    _popular(db)
    paginas_antes = db.pager.n_paginas
    assert paginas_antes > 3

    db.execute("DROP TABLE a")
    db.execute("CREATE TABLE b (id INT PRIMARY KEY, nome TEXT)")
    _popular(db, "b")

    # reaproveitou as paginas do heap antigo em vez de crescer o arquivo
    assert db.pager.n_paginas < paginas_antes * 2
    assert db.execute("SELECT COUNT(*) AS q FROM b").linhas == [{"q": 200}]
    db.fechar()


def test_free_list_persiste_entre_aberturas(tmp_path):
    db = _db(tmp_path, "fl.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    _popular(db)
    db.execute("DROP TABLE a")
    livres = len(db.pager.livres)
    assert livres > 0
    db.fechar()

    outra = _db(tmp_path, "fl.db")
    assert len(outra.pager.livres) == livres
    outra.execute("CREATE TABLE c (id INT PRIMARY KEY)")
    assert len(outra.pager.livres) < livres  # alocou da lista
    outra.fechar()


def test_drop_index_devolve_paginas(tmp_path):
    db = _db(tmp_path, "di.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    _popular(db)
    db.execute("CREATE INDEX ix_nome ON a (nome)")
    antes = db.pager.n_paginas
    db.execute("DROP INDEX ix_nome")
    assert db.pager.n_paginas == antes  # arquivo nao cresce
    assert len(db.pager.livres) > 0
    db.fechar()


# ------------------------------------------------------- ALTER INCREMENTAL


def test_alter_add_nao_reescreve_tabela(tmp_path):
    db = _db(tmp_path, "aa.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    _popular(db)
    paginas_antes = db.pager.n_paginas
    db.execute("ALTER TABLE a ADD COLUMN nivel INT DEFAULT 7")
    assert db.pager.n_paginas == paginas_antes  # nenhuma pagina nova
    assert db.execute("SELECT nivel FROM a WHERE id = 3").linhas == [{"nivel": 7}]
    assert db.execute("SELECT COUNT(*) AS q FROM a").linhas == [{"q": 200}]
    db.fechar()

    outra = _db(tmp_path, "aa.db")
    assert outra.execute("SELECT nivel FROM a WHERE id = 199").linhas == [{"nivel": 7}]
    outra.fechar()


def test_alter_add_null_continua_null(tmp_path):
    db = _db(tmp_path, "an.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY)")
    db.execute("INSERT INTO a VALUES (1)")
    db.execute("ALTER TABLE a ADD COLUMN obs TEXT")
    assert db.execute("SELECT obs FROM a").linhas == [{"obs": None}]
    db.fechar()


def test_alter_drop_e_logico_ate_o_vacuum(tmp_path):
    db = _db(tmp_path, "ad.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT, lixo TEXT)")
    db.execute("INSERT INTO a VALUES (1, 'ana', 'x'), (2, 'bruno', 'y')")
    db.execute("ALTER TABLE a DROP COLUMN lixo")
    assert [c["nome"] for c in db.schema("a")["colunas"]] == ["id", "nome"]
    assert db.execute("SELECT * FROM a").colunas == ["id", "nome"]
    assert db.execute("SELECT COUNT(*) AS q FROM a").linhas == [{"q": 2}]

    db.execute("VACUUM")
    assert [c["nome"] for c in db.schema("a")["colunas"]] == ["id", "nome"]
    assert db.execute("SELECT * FROM a").linhas[1]["nome"] == "bruno"
    db.fechar()


def test_alter_rename_column_sem_reescrever(tmp_path):
    db = _db(tmp_path, "ar.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    _popular(db, total=50)
    paginas_antes = db.pager.n_paginas
    db.execute("ALTER TABLE a RENAME COLUMN nome TO nome_completo")
    assert db.pager.n_paginas == paginas_antes
    assert db.execute("SELECT nome_completo FROM a WHERE id = 5").linhas == [{"nome_completo": "nome5"}]
    db.fechar()


# ---------------------------------------------------------- SNAPSHOT


def test_snapshot_nao_bloqueia_escritor(tmp_path):
    caminho = str(tmp_path / "snap.db")
    leitor = Database(caminho)
    leitor.execute("CREATE TABLE t (id INT PRIMARY KEY, n INT)")
    for i in range(1, 6):
        leitor.execute("INSERT INTO t VALUES (%d, %d)" % (i, i))
    leitor.execute("BEGIN SNAPSHOT")
    assert leitor.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 5}]

    escritor = Database(caminho)
    escritor.execute("INSERT INTO t VALUES (6, 6)")
    assert escritor.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 6}]
    # retrato do leitor continua congelado
    assert leitor.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 5}]
    leitor.execute("COMMIT")
    assert leitor.execute("SELECT COUNT(*) AS q FROM t").linhas == [{"q": 6}]
    leitor.fechar()
    escritor.fechar()


def test_snapshot_continua_somente_leitura(tmp_path):
    db = _db(tmp_path, "snap2.db")
    db.execute("CREATE TABLE t (id INT PRIMARY KEY)")
    db.execute("BEGIN SNAPSHOT")
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO t VALUES (1)")
    db.execute("ROLLBACK")
    db.execute("INSERT INTO t VALUES (1)")
    db.fechar()


# ------------------------------------------------------------- SCAN RAPIDO


def test_count_star_nao_decodifica_linha(tmp_path):
    db = _db(tmp_path, "cs.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    _popular(db, total=300)
    assert db.execute("SELECT COUNT(*) AS q FROM a").linhas == [{"q": 300}]
    assert db.execute("SELECT * FROM a").linhas[0] == {"id": 0, "nome": "nome0"}
    db.fechar()


def test_select_estrela_respeita_coluna_oculta(tmp_path):
    db = _db(tmp_path, "se.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT, extra INT)")
    db.execute("INSERT INTO a VALUES (1, 'ana', 9)")
    db.execute("ALTER TABLE a DROP COLUMN extra")
    linhas = db.execute("SELECT * FROM a").linhas
    assert linhas == [{"id": 1, "nome": "ana"}]
    db.fechar()


def test_drop_column_apaga_os_bytes_na_hora(tmp_path):
    db = _db(tmp_path, "dc.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT, lixo TEXT)")
    marcador = "LIXO-QUE-NAO-DEVE-SOBREVIVER"
    for i in range(120):
        db.execute("INSERT INTO a VALUES (%d, 'n%d', '%s')" % (i, i, marcador))
    db.execute("ALTER TABLE a DROP COLUMN lixo")
    assert db.execute("SELECT COUNT(*) AS q FROM a").linhas == [{"q": 120}]
    assert db.execute("SELECT * FROM a").colunas == ["id", "nome"]
    # a coluna sai do arquivo, nao fica esperando VACUUM
    assert marcador.encode() not in open(db.caminho, "rb").read()
    db.fechar()


def test_snapshot_comprime_paginas(tmp_path):
    db = _db(tmp_path, "sc.db")
    db.execute("CREATE TABLE a (id INT PRIMARY KEY, nome TEXT)")
    for i in range(400):
        db.execute("INSERT INTO a VALUES (%d, 'texto repetido %d')" % (i, i))
    db.execute("BEGIN SNAPSHOT")
    congelado = db.pager._snapshot
    bruto = sum(len(pagina) for pagina in congelado.values())
    assert bruto < len(congelado) * db.pager.page_size  # comprimido
    assert db.execute("SELECT COUNT(*) AS q FROM a").linhas == [{"q": 400}]
    db.execute("COMMIT")
    db.fechar()


def test_literal_negativo_no_where_e_no_insert(tmp_path):
    db = _db(tmp_path, "neg.db")
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, v INT)")
    db.execute("INSERT INTO t VALUES (1, -5), (2, 10)")
    assert db.execute("SELECT * FROM t WHERE v > -10 AND v < 0").linhas == [{"id": 1, "v": -5}]
    db.execute("UPDATE t SET v = v + -2 WHERE id = 2")
    assert db.execute("SELECT v FROM t WHERE id = 2").linhas == [{"v": 8}]
    db.fechar()


def test_indice_bigram_acha_duas_letras(tmp_path):
    db = _db(tmp_path, "big.db")
    db.execute("CREATE TABLE p (id INT PRIMARY KEY, nome TEXT)")
    for indice, nome in enumerate(["banana", "ABACAXI", "Ananindeua", "xyz"], start=1):
        db.execute("INSERT INTO p VALUES (%d, '%s')" % (indice, nome))
    db.execute("CREATE INDEX ix_big ON p USING BIGRAM (nome)")
    assert [linha["nome"] for linha in db.execute("SELECT nome FROM p WHERE nome LIKE '%na%'").linhas] == [
        "banana",
        "Ananindeua",
    ]
    plano = db.execute("EXPLAIN SELECT nome FROM p WHERE nome LIKE '%na%'").linhas[0]
    assert plano["indice"] == "ix_big"
    assert plano["detalhe"] == "LIKE com indice de bigrama"
    db.execute("DELETE FROM p WHERE id = 1")
    assert db.execute("SELECT nome FROM p WHERE nome LIKE '%na%'").linhas == [{"nome": "Ananindeua"}]
    db.fechar()


def test_bigram_pede_texto_e_prefere_trigram(tmp_path):
    db = _db(tmp_path, "big2.db")
    db.execute("CREATE TABLE p (id INT PRIMARY KEY, nome TEXT, n INT)")
    with pytest.raises(ErroSQL):
        db.execute("CREATE INDEX ix ON p USING BIGRAM (n)")
    for indice, nome in enumerate(["banana", "abacaxi"], start=1):
        db.execute("INSERT INTO p VALUES (%d, '%s', 0)" % (indice, nome))
    db.execute("CREATE INDEX ix_big ON p USING BIGRAM (nome)")
    db.execute("CREATE INDEX ix_tri ON p USING TRIGRAM (nome)")
    assert db.execute("EXPLAIN SELECT nome FROM p WHERE nome LIKE '%ana%'").linhas[0]["indice"] == "ix_tri"
    assert db.execute("EXPLAIN SELECT nome FROM p WHERE nome LIKE '%na%'").linhas[0]["indice"] == "ix_big"
    db.fechar()


def test_cache_de_paginas_e_lru_e_nao_congela(tmp_path):
    db = _db(tmp_path, "lru.db")
    db.execute("CREATE TABLE l (id INT PRIMARY KEY, nome TEXT)")
    recheio = "y" * 300
    for i in range(300):
        db.execute("INSERT INTO l VALUES (%d, '%s%d')" % (i, recheio, i))
    pager = db.pager
    assert pager.n_paginas > 12
    pager._cache_max = 4
    pager._cache.clear()

    for page_id in range(1, 12):
        pager.ler(page_id)
    # com cache cheio, pagina nova continua entrando (antes ficava de fora para sempre)
    assert len(pager._cache) <= 4
    assert 11 in pager._cache
    assert 1 not in pager._cache  # a mais antiga saiu
    # releitura da pagina quente nao vai ao disco e nao muda a ordem errada
    pager.ler(11)
    assert list(pager._cache)[-1] == 11
    # dado continua correto depois da troca de cache
    assert db.execute("SELECT COUNT(*) AS total FROM l").linhas == [{"total": 300}]
    db.fechar()


def test_explain_analyze_mede_tempo(tmp_path):
    db = _db(tmp_path, "ea.db")
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, valor INT)")
    for i in range(50):
        db.execute("INSERT INTO t VALUES (%d, %d)" % (i, i))
    linha = db.execute("EXPLAIN ANALYZE SELECT * FROM t WHERE id = 7").linhas[0]
    assert "tempo_ms" in linha and linha["tempo_ms"] >= 0
    assert db.execute("EXPLAIN ANALYZE SELECT * FROM t WHERE id = 7").mensagem.endswith("ms")
    db.fechar()


def test_hash_join_devolve_o_mesmo_resultado(tmp_path, monkeypatch):
    db = _db(tmp_path, "hj.db")
    db.execute("CREATE TABLE cliente (id INT PRIMARY KEY, nome TEXT)")
    db.execute("CREATE TABLE pedido (id INT PRIMARY KEY, cliente_id INT, valor REAL)")
    for i in range(30):
        db.execute("INSERT INTO cliente VALUES (%d, 'c%d')" % (i, i))
    for i in range(40):
        db.execute("INSERT INTO pedido VALUES (%d, %d, %f)" % (i, i % 25, i * 1.5))
    consulta = ("SELECT cliente.nome, COUNT(*) AS total FROM cliente "
                "JOIN pedido ON pedido.cliente_id = cliente.id GROUP BY cliente.nome ORDER BY cliente.nome")
    rapido = db.execute(consulta).linhas
    monkeypatch.setenv("TUBARAO_NO_HASH_JOIN", "1")
    antigo = db.execute(consulta).linhas
    monkeypatch.delenv("TUBARAO_NO_HASH_JOIN")
    assert rapido == antigo
    assert len(rapido) > 0
    db.fechar()


def test_analyze_muda_o_plano_conforme_a_faixa(tmp_path):
    db = _db(tmp_path, "an.db")
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, valor INT)")
    for i in range(400):
        db.execute("INSERT INTO t VALUES (%d, %d)" % (i, i))
    db.execute("ANALYZE t")
    estreita = db.execute("EXPLAIN SELECT id FROM t WHERE id > 380").linhas[0]["acesso"]
    larga = db.execute("EXPLAIN SELECT id FROM t WHERE id > 5").linhas[0]["acesso"]
    assert estreita == "INDEX SEEK"
    assert larga == "SCAN"
    assert len(db.execute("SELECT id FROM t WHERE id > 380").linhas) == 19
    assert len(db.execute("SELECT id FROM t WHERE id > 5").linhas) == 394
    db.fechar()


def test_estatisticas_sobrevivem_a_reabertura(tmp_path):
    db = _db(tmp_path, "an2.db")
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, valor INT)")
    for i in range(120):
        db.execute("INSERT INTO t VALUES (%d, %d)" % (i, i))
    db.execute("ANALYZE t")
    db.fechar()
    outra = _db(tmp_path, "an2.db")
    estatisticas = outra._meta("t").get("estatisticas") or {}
    assert estatisticas.get("linhas") == 120
    assert estatisticas["colunas"]["valor"]["max"] == 119
    outra.fechar()
