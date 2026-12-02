"""Cria o banco de demonstracao com as tabelas que os exemplos do console usam.

Roda antes de subir o servidor do site. Idempotente: se as tabelas ja' existem
e tem linhas, nao faz nada.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tubaraodb.engine import Database  # noqa: E402


def semear(caminho):
    db = Database(caminho)
    existentes = set(db.tabelas())
    if not {"itens", "pedidos"}.issubset(existentes):
        db.execute("CREATE TABLE pedidos (id INT PRIMARY KEY, cliente TEXT)")
        db.execute("CREATE TABLE itens (id INT PRIMARY KEY, pedido_id INT, valor REAL, pago BOOL)")
        db.execute("BEGIN")
        clientes = ["Ana", "Bruno", "Carla", "Diego", "Elisa"]
        for i in range(1, 6):
            db.execute("INSERT INTO pedidos VALUES (%d, '%s')" % (i, clientes[i - 1]))
        valores = [(1, 1, 129.9), (2, 1, 42.0), (3, 2, 87.5), (4, 3, 310.0),
                   (5, 3, 15.0), (6, 4, 199.9), (7, 5, 64.4), (8, 5, 250.0)]
        for item_id, pedido_id, valor in valores:
            pago = "true" if item_id % 3 == 0 else "false"
            db.execute("INSERT INTO itens VALUES (%d, %d, %f, %s)" % (item_id, pedido_id, valor, pago))
        db.execute("COMMIT")
        db.execute("ANALYZE itens")
        db.execute("ANALYZE pedidos")
        print("demo semeado: %s" % caminho)
    else:
        print("demo ja' tinha dados: %s" % caminho)
    db.fechar()


if __name__ == "__main__":
    semear(sys.argv[1] if len(sys.argv) > 1 else "/tmp/demo_live.db")
