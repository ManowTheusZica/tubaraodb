"""Join por igualdade: hash join contra nested loop (o modo antigo)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LINHAS = int(sys.argv[1]) if len(sys.argv) > 1 else 1200


def montar():
    from tubaraodb.engine import Database
    caminho = "/tmp/join_bench.db"
    for sufixo in ("", "-wal"):
        try:
            os.remove(caminho + sufixo)
        except OSError:
            pass
    db = Database(caminho)
    db.execute("CREATE TABLE cliente (id INT PRIMARY KEY, nome TEXT)")
    db.execute("CREATE TABLE pedido (id INT PRIMARY KEY, cliente_id INT, valor REAL)")
    db.execute("BEGIN")
    for i in range(LINHAS):
        db.execute("INSERT INTO cliente VALUES (%d, 'cliente%d')" % (i, i))
    for i in range(LINHAS):
        db.execute("INSERT INTO pedido VALUES (%d, %d, %f)" % (i, i % LINHAS, i * 1.5))
    db.execute("COMMIT")
    return db


db = montar()
consulta = ("SELECT cliente.nome, COUNT(*) AS total FROM cliente "
            "JOIN pedido ON pedido.cliente_id = cliente.id GROUP BY cliente.nome")


def medir(rotulo):
    inicio = time.perf_counter()
    resultado = db.execute(consulta)
    tempo = (time.perf_counter() - inicio) * 1000
    print("%-12s %8.1f ms  (%d linhas)" % (rotulo, tempo, len(resultado.linhas)))
    return tempo


os.environ["TUBARAO_NO_HASH_JOIN"] = "1"
antigo = medir("nested loop")
os.environ.pop("TUBARAO_NO_HASH_JOIN")
novo = medir("hash join")
print("ganho: %.1fx" % (antigo / novo if novo else 0))
db.fechar()
