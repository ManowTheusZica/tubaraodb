"""Processo que escreve sem parar, para o teste de queda (kill -9)."""
import sys

sys.path.insert(0, sys.argv[2])

from tubaraodb import Database  # noqa: E402

db = Database(sys.argv[1], sincronizar=True)
try:
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, valor TEXT)")
except Exception:
    pass

indice = 0
while True:
    db.execute("INSERT INTO t VALUES (%d, 'linha-%d')" % (indice, indice))
    indice += 1
