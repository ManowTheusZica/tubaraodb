import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from tubaraodb.engine import Database
from tubaraodb.server import criar_handler


def _post(base, sql):
    dados = json.dumps({"sql": sql}).encode("utf-8")
    pedido = urllib.request.Request(
        base + "/sql", data=dados, headers={"Content-Type": "application/json"}
    )
    try:
        resposta = urllib.request.urlopen(pedido, timeout=5)
        return resposta.status, json.loads(resposta.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _get(base, rota):
    resposta = urllib.request.urlopen(base + rota, timeout=5)
    return resposta.status, resposta.read().decode("utf-8")


class EstadoFalso:
    def __init__(self, caminho):
        self.db = Database(caminho, sincronizar=False)
        self.trava = threading.Lock()


@pytest.fixture()
def servidor(tmp_path):
    estado = EstadoFalso(str(tmp_path / "api.db"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), criar_handler(estado))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    yield base, estado
    httpd.shutdown()
    httpd.server_close()
    estado.db.fechar()


def test_health(servidor):
    base, _estado = servidor
    codigo, corpo = _get(base, "/health")
    assert codigo == 200
    assert json.loads(corpo)["status"] == "ok"


def test_playground_serve_html(servidor):
    base, _estado = servidor
    codigo, corpo = _get(base, "/")
    assert codigo == 200
    assert "TubarãoDB" in corpo


def test_sql_cria_insere_e_consulta(servidor):
    base, _estado = servidor
    _codigo, corpo = _post(base, "CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
    assert corpo["message"] == "tabela t criada"

    _codigo, corpo = _post(base, "INSERT INTO t VALUES (1, 'Ana'), (2, 'Bia')")
    assert corpo["rows_affected"] == 2

    codigo, corpo = _post(base, "SELECT * FROM t ORDER BY id")
    assert codigo == 200
    assert corpo["columns"] == ["id", "nome"]
    assert [linha["nome"] for linha in corpo["rows"]] == ["Ana", "Bia"]


def test_stats_e_schema(servidor):
    base, _estado = servidor
    _post(base, "CREATE TABLE t (id INT PRIMARY KEY)")
    _post(base, "INSERT INTO t VALUES (1)")
    codigo, corpo = _get(base, "/stats")
    assert codigo == 200
    assert json.loads(corpo)["tabelas"] == {"t": 1}

    codigo, corpo = _get(base, "/schema")
    assert json.loads(corpo)["tabelas"]["t"]["pk"] == "id"


def test_erro_de_sql_vira_400(servidor):
    base, _estado = servidor
    codigo, corpo = _post(base, "SELECT * FROM nao_existe")
    assert codigo == 400
    assert "nao existe" in corpo["erro"]

    codigo, corpo = _post(base, "")
    assert codigo == 400


def test_rota_desconhecida_404(servidor):
    base, _estado = servidor
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _get(base, "/nao-existe")
    assert excinfo.value.code == 404


def test_json_invalido_vira_400(servidor):
    base, _estado = servidor
    pedido = urllib.request.Request(
        base + "/sql", data=b"{nao e json", headers={"Content-Type": "application/json"}
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(pedido, timeout=5)
    assert excinfo.value.code == 400


def test_multiplos_comandos_numa_requisicao(servidor):
    base, _estado = servidor
    sql = (
        "CREATE TABLE t (id INT PRIMARY KEY, nome TEXT);"
        "INSERT INTO t VALUES (1, 'Ana');"
        "SELECT * FROM t"
    )
    codigo, corpo = _post(base, sql)
    assert codigo == 200
    assert corpo["executed"] == 3
    assert corpo["rows"][0]["nome"] == "Ana"
