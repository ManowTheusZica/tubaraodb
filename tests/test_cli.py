from tubaraodb.cli import formatar_tabela, main


def _rodar(monkeypatch, entradas):
    fila = iter(entradas)

    def falso_input(_prompt=""):
        try:
            return next(fila)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr("builtins.input", falso_input)


def test_formatar_tabela_alinhada():
    saida = formatar_tabela(["id", "nome"], [{"id": 1, "nome": "Ana"}, {"id": 22, "nome": None}])
    linhas = saida.splitlines()
    assert linhas[0].startswith("id")
    assert "NULL" in linhas[3]


def test_formatar_tabela_vazia():
    assert formatar_tabela([], []) == "(sem colunas)"


def test_cli_executa_sql(tmp_path, monkeypatch, capsys):
    _rodar(
        monkeypatch,
        [
            "CREATE TABLE t (id INT PRIMARY KEY, nome TEXT);",
            "INSERT INTO t VALUES (1, 'Ana');",
            "SELECT * FROM t;",
            ".quit",
        ],
    )
    assert main([str(tmp_path / "cli.db")]) == 0
    saida = capsys.readouterr().out
    assert "tabela t criada" in saida
    assert "Ana" in saida
    assert "1 linha(s)" in saida


def test_cli_comandos_de_meta(tmp_path, monkeypatch, capsys):
    sql = tmp_path / "script.sql"
    sql.write_text("CREATE TABLE x (a INT);\nINSERT INTO x VALUES (7);\n", encoding="utf-8")
    _rodar(
        monkeypatch,
        [
            "CREATE TABLE t (id INT PRIMARY KEY);",
            ".tables",
            ".schema t",
            ".stats",
            ".check",
            ".read %s" % sql,
            ".help",
            ".inexistente",
            "SELECT * FROM x;",
            ".quit",
        ],
    )
    main([str(tmp_path / "meta.db")])
    saida = capsys.readouterr().out
    assert "t" in saida
    assert "PRIMARY KEY" in saida
    assert "paginas" in saida
    assert "comando desconhecido" in saida
    assert "7" in saida


def test_cli_erro_de_sql_nao_derruba_o_repl(tmp_path, monkeypatch, capsys):
    _rodar(monkeypatch, ["SELECT * FROM nada;", "SELECT 1;", ".quit"])
    main([str(tmp_path / "erro.db")])
    saida = capsys.readouterr().out
    assert "erro:" in saida


def test_cli_sai_com_eof(tmp_path, monkeypatch):
    _rodar(monkeypatch, [])
    assert main([str(tmp_path / "eof.db")]) == 0


def test_cli_schema_sem_argumento(tmp_path, monkeypatch, capsys):
    _rodar(monkeypatch, [".schema", ".quit"])
    main([str(tmp_path / "sem.db")])
    assert "uso: .schema" in capsys.readouterr().out
