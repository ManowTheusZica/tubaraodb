import pytest

from tubaraodb.parser import ErroSintaxe, parse, tokenizar


def test_create_table_com_pk():
    ast = parse("CREATE TABLE clientes (id INT PRIMARY KEY, nome TEXT, saldo REAL)")
    assert ast["tipo"] == "create"
    assert ast["tabela"] == "clientes"
    assert ast["pk"] == "id"
    assert [coluna["nome"] for coluna in ast["colunas"]] == ["id", "nome", "saldo"]


def test_create_com_varchar():
    ast = parse("CREATE TABLE t (a VARCHAR(20), b BOOLEAN)")
    assert ast["colunas"][0]["tipo_bruto"] == "VARCHAR"


def test_insert_sem_colunas_multiplas_linhas():
    ast = parse("INSERT INTO t VALUES (1, 'a'), (2, 'b')")
    assert ast["tipo"] == "insert"
    assert ast["colunas"] is None
    assert ast["linhas"] == [[1, "a"], [2, "b"]]


def test_insert_com_colunas():
    ast = parse("INSERT INTO t (b, a) VALUES ('x', 1)")
    assert ast["colunas"] == ["b", "a"]
    assert ast["linhas"] == [["x", 1]]


def test_select_completo():
    ast = parse(
        "SELECT nome, saldo FROM contas WHERE saldo > 100 AND ativo = true "
        "ORDER BY saldo DESC, nome ASC LIMIT 10 OFFSET 5"
    )
    assert [item.get("nome") for item in ast["colunas"]] == ["nome", "saldo"]
    assert ast["ordem"] == [("saldo", False), ("nome", True)]
    assert ast["limite"] == 10
    assert ast["offset"] == 5
    assert ast["onde"]["op"] == "and"


def test_select_estrela():
    assert parse("SELECT * FROM t")["colunas"] == [{"tipo": "estrela"}]


def test_where_com_or_e_parenteses():
    ast = parse("SELECT * FROM t WHERE (a = 1 OR b = 2) AND c = 3")
    assert ast["onde"]["op"] == "and"
    assert ast["onde"]["esquerda"]["op"] == "or"


def test_where_not_like_in_is_null():
    assert parse("SELECT * FROM t WHERE NOT a = 1")["onde"]["op"] == "not"
    assert parse("SELECT * FROM t WHERE nome LIKE 'a%'")["onde"]["op"] == "like"
    assert parse("SELECT * FROM t WHERE a IN (1, 2)")["onde"]["lista"] == [1, 2]
    assert parse("SELECT * FROM t WHERE a IS NULL")["onde"]["negado"] is False
    assert parse("SELECT * FROM t WHERE a IS NOT NULL")["onde"]["negado"] is True


def test_update_e_delete():
    ast = parse("UPDATE t SET a = 1, b = 'x' WHERE id = 7")
    assert ast["sets"] == [
        ("a", {"op": "lit", "valor": 1}),
        ("b", {"op": "lit", "valor": "x"}),
    ]
    ast = parse("DELETE FROM t WHERE id = 1")
    assert ast["tipo"] == "delete"


def test_drop_table():
    assert parse("DROP TABLE t")["tabela"] == "t"


def test_comentario_e_string_com_aspas_duplas():
    ast = parse("SELECT * FROM t -- comentario\nWHERE nome = 'O''Brien'")
    assert ast["onde"]["direita"]["valor"] == "O'Brien"


def test_ponto_e_virgula_final_e_aceito():
    assert parse("SELECT * FROM t;")["tipo"] == "select"


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "SELECT",
        "SELECT * FROM",
        "SELECT * FROM t WHERE",
        "INSERT INTO t VALUES",
        "INSERT INTO t VALUES (1,)",
        "CREATE TABLE t (a INVALIDO)",
        "CREATE TABLE t (a INT",
        "SELECT * FROM t ORDER nome",
        "SELECT * FROM t LIMIT -1",
        "DROP t",
        "FOO BAR",
        "SELECT * FROM t WHERE nome = 'sem fim",
        "SELECT * FROM t @",
        "SELECT * FROM t WHERE a IN ()",
    ],
)
def test_sql_invalido_levanta_erro(sql):
    with pytest.raises(ErroSintaxe):
        parse(sql)


def test_erro_carrega_posicao():
    with pytest.raises(ErroSintaxe) as excinfo:
        parse("SELECT * FROM")
    assert excinfo.value.posicao >= 0


def test_tokenizar_operadores():
    tipos = [(token.tipo, token.valor) for token in tokenizar("a <= 2 <> 'x'")]
    assert ("OP", "<=") in tipos
    assert ("OP", "<>") in tipos


def test_dividir_comandos_respeita_ponto_e_virgula_em_string():
    from tubaraodb.parser import dividir_comandos

    assert dividir_comandos("SELECT * FROM t WHERE nome = 'a;b'; SELECT 1") == [
        "SELECT * FROM t WHERE nome = 'a;b'",
        "SELECT 1",
    ]


def test_dividir_comandos_ignora_comentario_e_vazio():
    from tubaraodb.parser import dividir_comandos

    assert dividir_comandos("-- nada; aqui\nSELECT 1;;") == ["SELECT 1"]
    assert dividir_comandos("   ") == []


def test_create_e_drop_com_if():
    assert parse("CREATE TABLE IF NOT EXISTS t (a INT)")["se_nao_existir"] is True
    assert parse("DROP TABLE IF EXISTS t")["se_existir"] is True
    assert parse("CREATE TABLE t (a INT)")["se_nao_existir"] is False
