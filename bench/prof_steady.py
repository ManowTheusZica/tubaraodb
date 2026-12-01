import sys
import time

sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database

d = Database('/tmp/like.db')


def med(fn, n=15):
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append(time.perf_counter() - t)
    ts.sort()
    return ts[len(ts) // 2] * 1000


for termo in ('rugc', 'udma', 'zzzz', 'ab'):
    print(termo, '%.3f ms' % med(lambda: d.execute("SELECT * FROM t WHERE nome LIKE '%%%s%%'" % termo)))
d.fechar()
