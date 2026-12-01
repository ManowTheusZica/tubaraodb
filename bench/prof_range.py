import cProfile
import io
import os
import pstats
import sys

sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database

caminho = '/tmp/prof_range.db'
for sufixo in ('', '-wal'):
    try:
        os.remove(caminho + sufixo)
    except OSError:
        pass

db = Database(caminho)
db.execute('CREATE TABLE t (id INT PRIMARY KEY, nome TEXT, valor REAL)')
db.execute('BEGIN')
for i in range(2000):
    db.execute("INSERT INTO t VALUES (%d, 'nome%d', %f)" % (i, i, i * 1.5))
db.execute('COMMIT')

pr = cProfile.Profile()
pr.enable()
for _ in range(30):
    db.execute('SELECT * FROM t WHERE id >= 100 AND id < 150')
pr.disable()
s = io.StringIO()
pstats.Stats(pr, stream=s).sort_stats('tottime').print_stats(12)
print(s.getvalue()[:2200])
db.fechar()
