import sys, time, sqlite3
sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database


def medir(fn, n=7):
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        r = fn()
        ts.append(time.perf_counter() - t)
    ts.sort()
    return ts[len(ts) // 2] * 1000, r


d = Database('/tmp/like.db')
for termo in ('ubc', 'zqk', 'nome', 'ab'):
    ms, r = medir(lambda: d.execute("SELECT * FROM t WHERE nome LIKE '%%%s%%'" % termo))
    print('tubarao LIKE %%%s%%: %.2f ms (%d linhas)' % (termo, ms, len(r.linhas)))
d.fechar()

c = sqlite3.connect('/tmp/like_sql.db')
for termo in ('ubc', 'zqk', 'nome', 'ab'):
    ms, r = medir(lambda: c.execute("SELECT * FROM t WHERE nome LIKE ?", ('%' + termo + '%',)).fetchall())
    print('sqlite  LIKE %%%s%%: %.2f ms (%d linhas)' % (termo, ms, len(r)))
