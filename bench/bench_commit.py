import os
import sqlite3
import sys
import time

sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database

contador = {"fsync": 0}
_original = os.fsync


def fsync_contado(fd):
    contador["fsync"] += 1
    return _original(fd)


os.fsync = fsync_contado

caminho = "/tmp/commit_bench.db"
for s in ("", "-wal"):
    try:
        os.remove(caminho + s)
    except OSError:
        pass

d = Database(caminho)
d.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
contador["fsync"] = 0
inicio = time.perf_counter()
for i in range(100):
    d.execute("INSERT INTO t VALUES (%d, 'nome%d')" % (i, i))
durou = time.perf_counter() - inicio
print("tubarao: %.0f inserts/s | %.2f ms por commit | fsync por commit: %.2f"
      % (100 / durou, durou * 1000 / 100, contador["fsync"] / 100.0))
d.fechar()

os.fsync = _original

for sufixo in ("", "-wal", "-shm"):
    try:
        os.remove("/tmp/commit_sqlite.db" + sufixo)
    except OSError:
        pass

con = sqlite3.connect("/tmp/commit_sqlite.db")
con.execute("PRAGMA journal_mode=WAL")
con.execute("PRAGMA synchronous=FULL")
con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, nome TEXT)")
con.commit()
inicio = time.perf_counter()
for i in range(100):
    con.execute("INSERT INTO t VALUES (?, ?)", (i, "nome%d" % i))
    con.commit()
durou = time.perf_counter() - inicio
print("sqlite : %.0f inserts/s | %.2f ms por commit" % (100 / durou, durou * 1000 / 100))
