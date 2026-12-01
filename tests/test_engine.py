import pytest

from tubaraodb import Database, ErroSQL


@pytest.fixture()
def db(tmp_path):
    banco = Database(tmp_path / "teste.db", sincronizar=False)
    banco.execute(
        "CREATE TABLE contas (id INT PRIMARY KEY, nome TEXT, saldo REAL, ativo BOOL)"
    )
    yield banco
    banco.fechar()


def test_insert_e_select(db):
    db.execute("INSERT INTO contas VALUES (1, 'Ana', 10.5, true)")
    resultado = db.execute("SELECT * FROM contas")
    assert resultado.colunas == ["id", "nome", "saldo", "ativo"]
    assert resultado.linhas == [{"id": 1, "nome": "Ana", "saldo": 10.5, "ativo": True}]


def test_insert_multiplas_linhas_conta_afetadas(db):
    resultado = db.execute(
        "INSERT INTO contas VALUES (1, 'Ana', 1, true), (2, 'Bia', 2, false)"
    )
    assert resultado.afetadas == 2
    assert len(db.execute("SELECT * FROM contas").linhas) == 2


def test_insert_parcial_preenche_null(db):
    db.execute("INSERT INTO contas (id, nome) VALUES (5, 'Caio')")
    linha = db.execute("SELECT * FROM contas").linhas[0]
    assert linha["saldo"] is None
    assert linha["ativo"] is None


def test_coercao_de_tipos(db):
    db.execute("INSERT INTO contas VALUES ('7', 42, '1,5', 'true')")
    linha = db.execute("SELECT * FROM contas").linhas[0]
    assert linha["id"] == 7
    assert linha["nome"] == "42"
    assert linha["saldo"] == 1.5
    assert linha["ativo"] is True


def test_coercao_invalida(db):
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas VALUES ('abc', 'x', 1, true)")


def test_bool_nao_vira_int(db):
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas VALUES (true, 'x', 1, true)")


def test_pk_duplicada(db):
    db.execute("INSERT INTO contas VALUES (1, 'Ana', 1, true)")
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas VALUES (1, 'Outra', 2, false)")


def test_pk_nula(db):
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas (nome) VALUES ('Sem id')")


def test_coluna_inexistente(db):
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas (inexistente) VALUES (1)")
    with pytest.raises(ErroSQL):
        db.execute("SELECT fantasma FROM contas")
    with pytest.raises(ErroSQL):
        db.execute("SELECT * FROM contas WHERE fantasma = 1")


def test_tabela_inexistente(db):
    with pytest.raises(ErroSQL):
        db.execute("SELECT * FROM nada")


def test_contagem_de_valores_errada(db):
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas VALUES (1, 'a')")
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas (id, nome) VALUES (1)")


def test_where_comparacoes(db):
    db.execute(
        "INSERT INTO contas VALUES (1, 'a', 10, true), (2, 'b', 20, true), (3, 'c', 30, false)"
    )
    assert len(db.execute("SELECT * FROM contas WHERE saldo > 10").linhas) == 2
    assert len(db.execute("SELECT * FROM contas WHERE saldo >= 20").linhas) == 2
    assert len(db.execute("SELECT * FROM contas WHERE saldo < 20").linhas) == 1
    assert len(db.execute("SELECT * FROM contas WHERE saldo <= 20").linhas) == 2
    assert len(db.execute("SELECT * FROM contas WHERE saldo <> 20").linhas) == 2


def test_where_logico(db):
    db.execute(
        "INSERT INTO contas VALUES (1, 'a', 10, true), (2, 'b', 20, true), (3, 'c', 30, false)"
    )
    assert len(db.execute("SELECT * FROM contas WHERE ativo = true AND saldo > 10").linhas) == 1
    assert len(db.execute("SELECT * FROM contas WHERE saldo = 10 OR saldo = 30").linhas) == 2
    assert len(db.execute("SELECT * FROM contas WHERE NOT ativo = true").linhas) == 1


def test_where_comparando_colunas(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 10, true), (2, 'b', 20, false)")
    resultado = db.execute("SELECT * FROM contas WHERE saldo > id")
    assert len(resultado.linhas) == 2


def test_like(db):
    db.execute("INSERT INTO contas VALUES (1, 'Maria', 1, true), (2, 'Marcos', 1, true), (3, 'Joao', 1, true)")
    assert len(db.execute("SELECT * FROM contas WHERE nome LIKE 'Mar%'").linhas) == 2
    assert len(db.execute("SELECT * FROM contas WHERE nome LIKE '_oao'").linhas) == 1
    assert len(db.execute("SELECT * FROM contas WHERE nome LIKE '%o'").linhas) == 1


def test_in_e_null(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true), (2, 'b', NULL, false)")
    assert len(db.execute("SELECT * FROM contas WHERE id IN (1, 5)").linhas) == 1
    assert len(db.execute("SELECT * FROM contas WHERE saldo IS NULL").linhas) == 1
    assert len(db.execute("SELECT * FROM contas WHERE saldo IS NOT NULL").linhas) == 1


def test_order_by_e_nulos_por_ultimo(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', NULL, true), (2, 'b', 5, true), (3, 'c', 1, true)")
    valores = [linha["saldo"] for linha in db.execute("SELECT * FROM contas ORDER BY saldo").linhas]
    assert valores == [1, 5, None]
    valores = [linha["id"] for linha in db.execute("SELECT * FROM contas ORDER BY id DESC").linhas]
    assert valores == [3, 2, 1]


def test_limit_e_offset(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true), (2, 'b', 2, true), (3, 'c', 3, true)")
    linhas = db.execute("SELECT * FROM contas ORDER BY id LIMIT 1 OFFSET 1").linhas
    assert [linha["id"] for linha in linhas] == [2]


def test_update_em_massa(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true), (2, 'b', 2, true)")
    resultado = db.execute("UPDATE contas SET ativo = false")
    assert resultado.afetadas == 2
    assert all(linha["ativo"] is False for linha in db.execute("SELECT * FROM contas").linhas)


def test_update_mantendo_a_propria_pk(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true)")
    db.execute("UPDATE contas SET id = 1, saldo = 9 WHERE id = 1")
    assert db.execute("SELECT saldo FROM contas").linhas[0]["saldo"] == 9


def test_update_pk_conflitante(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true), (2, 'b', 2, true)")
    with pytest.raises(ErroSQL):
        db.execute("UPDATE contas SET id = 1 WHERE id = 2")


def test_update_coluna_inexistente(db):
    with pytest.raises(ErroSQL):
        db.execute("UPDATE contas SET nada = 1")


def test_delete(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true), (2, 'b', 2, true)")
    assert db.execute("DELETE FROM contas WHERE id = 1").afetadas == 1
    assert db.execute("DELETE FROM contas").afetadas == 1
    assert db.execute("SELECT * FROM contas").linhas == []


def test_drop_e_recriar(db):
    db.execute("DROP TABLE contas")
    assert db.tabelas() == []
    with pytest.raises(ErroSQL):
        db.execute("DROP TABLE contas")
    db.execute("CREATE TABLE contas (id INT PRIMARY KEY)")
    assert db.tabelas() == ["contas"]


def test_create_tabela_duplicada(db):
    with pytest.raises(ErroSQL):
        db.execute("CREATE TABLE contas (id INT)")


def test_create_coluna_duplicada(db):
    with pytest.raises(ErroSQL):
        db.execute("CREATE TABLE x (a INT, a TEXT)")


def test_registro_grande_demais(db):
    with pytest.raises(ErroSQL):
        db.execute("INSERT INTO contas VALUES (1, '%s', 1, true)" % ("a" * 5000))


def test_persistencia_entre_aberturas(tmp_path):
    caminho = tmp_path / "persist.db"
    banco = Database(caminho, sincronizar=False)
    banco.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
    banco.execute("INSERT INTO t VALUES (1, 'guardado')")
    banco.fechar()

    banco = Database(caminho, sincronizar=False)
    assert banco.execute("SELECT * FROM t").linhas == [{"id": 1, "nome": "guardado"}]
    banco.fechar()


def test_estatisticas_e_verificacao(db):
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true)")
    estatisticas = db.estatisticas()
    assert estatisticas["tabelas"] == {"contas": 1}
    assert estatisticas["paginas"] >= 3
    assert db.verificar()["corrompidas"] == []


def test_schema(db):
    schema = db.schema("contas")
    assert schema["pk"] == "id"
    assert schema["linhas"] == 0
    assert [coluna["nome"] for coluna in schema["colunas"]] == ["id", "nome", "saldo", "ativo"]


def test_multiplas_tabelas(db):
    db.execute("CREATE TABLE outro (id INT PRIMARY KEY, valor TEXT)")
    db.execute("INSERT INTO outro VALUES (1, 'x')")
    db.execute("INSERT INTO contas VALUES (1, 'a', 1, true)")
    assert db.tabelas() == ["contas", "outro"]
    assert db.estatisticas()["tabelas"] == {"contas": 1, "outro": 1}


def test_indice_sobrevive_a_muitas_insercoes(db):
    # passa de uma pagina de folha (254 chaves), forcando split
    for i in range(700):
        db.execute("INSERT INTO contas VALUES (%d, 'n%d', %f, true)" % (i, i, i * 0.5))
    assert db.execute("SELECT * FROM contas WHERE id = 0").linhas[0]["nome"] == "n0"
    assert db.execute("SELECT * FROM contas WHERE id = 350").linhas[0]["id"] == 350
    assert db.execute("SELECT * FROM contas WHERE id = 699").linhas[0]["id"] == 699
    assert db.execute("SELECT * FROM contas WHERE id = 700").linhas == []


def test_busca_por_faixa_usa_indice(db):
    for i in range(400):
        db.execute("INSERT INTO contas VALUES (%d, 'n%d', 1, true)" % (i, i))
    faixa = db.execute("SELECT id FROM contas WHERE id >= 100 AND id <= 110")
    assert [linha["id"] for linha in db.execute("SELECT id FROM contas WHERE id >= 100 ORDER BY id").linhas][:11] == list(range(100, 111))
    assert len(db.execute("SELECT id FROM contas WHERE id > 395").linhas) == 4
    assert len(db.execute("SELECT id FROM contas WHERE id < 5").linhas) == 5
    assert faixa.afetadas == 0


def test_delete_e_update_mantem_indice(db):
    for i in range(300):
        db.execute("INSERT INTO contas VALUES (%d, 'n%d', 0, true)" % (i, i))
    db.execute("DELETE FROM contas WHERE id = 150")
    assert db.execute("SELECT * FROM contas WHERE id = 150").linhas == []
    with pytest.raises(ErroSQL):
        db.execute("UPDATE contas SET id = 5 WHERE id = 10")  # colide com chave existente
    db.execute("UPDATE contas SET id = 10000 WHERE id = 20")
    assert db.execute("SELECT * FROM contas WHERE id = 20").linhas == []
    assert db.execute("SELECT * FROM contas WHERE id = 10000").linhas[0]["nome"] == "n20"
    assert db.execute("INSERT INTO contas VALUES (500, 'novo', 0, true)").afetadas == 1


def test_indice_reabre_com_o_banco(tmp_path):
    caminho = tmp_path / "idx.db"
    banco = Database(caminho, sincronizar=False)
    banco.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
    for i in range(400):
        banco.execute("INSERT INTO t VALUES (%d, 'n%d')" % (i, i))
    banco.fechar()

    banco = Database(caminho, sincronizar=False)
    assert banco.execute("SELECT * FROM t WHERE id = 399").linhas[0]["nome"] == "n399"
    assert len(banco.execute("SELECT * FROM t").linhas) == 400
    banco.fechar()


def test_if_not_exists_e_if_exists(db):
    db.execute("CREATE TABLE IF NOT EXISTS contas (id INT PRIMARY KEY)")
    assert db.execute("SELECT * FROM contas").linhas == []
    db.execute("DROP TABLE IF EXISTS nada")
    with pytest.raises(ErroSQL):
        db.execute("DROP TABLE nada")
