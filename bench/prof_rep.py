import os
import random
import string
import sys
import time

sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database

random.seed(11)
palavras = ["".join(random.choices(string.ascii_lowercase, k=random.randint(4, 9))) for _ in range(400)]
nomes = [random.choice(palavras) + " " + random.choice(palavras) for _ in range(8000)]

caminho = '/tmp/rep.db'
for s in ('', '-wal'):
    try:
        os.remove(caminho + s)
    except OSError:
        pass

d = Database(caminho)
d.execute('CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)')
d.execute('CREATE INDEX ix_id ON t (id)')
d.execute('CREATE INDEX ix_tri ON t USING TRIGRAM (nome)')
d.execute('BEGIN')
for i, n in enumerate(nomes):
    d.execute("INSERT INTO t VALUES (%d, '%s')" % (i, n))
d.execute('COMMIT')


def med(fn, n=15):
    fn()
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append(time.perf_counter() - t)
    ts.sort()
    return ts[len(ts) // 2] * 1000


for termo in ('rugc', 'udma', 'zzzz'):
    print(termo, '%.3f ms' % med(lambda: d.execute("SELECT * FROM t WHERE nome LIKE '%%%s%%'" % termo)))
print('explain:', d.execute("EXPLAIN SELECT * FROM t WHERE nome LIKE '%rugc%'").linhas)
d.fechar()
