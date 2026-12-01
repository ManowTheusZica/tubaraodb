import sys
import time

sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database

d = Database('/tmp/rep.db')
comando = d._ast("SELECT * FROM t WHERE nome LIKE '%rugc%'")
meta = d._meta('t')
onde = comando['onde']

for _ in range(3):
    d._plano_like(meta, onde)

t = time.perf_counter()
for _ in range(50):
    rids = d._plano_like(meta, onde)
print('plano_like: %.3f ms  (%d rids)' % ((time.perf_counter() - t) / 50 * 1000, len(rids)))

tabela = d._tabela('t')
alias = 't'
t = time.perf_counter()
for _ in range(50):
    linhas = []
    for rid in rids:
        linha = tabela.ler_rid(rid)
        completa = d._linha_unica(alias, meta, linha)
        if d._valor(onde, completa, meta):
            linhas.append(completa)
print('ler+decode+like: %.3f ms (%d linhas)' % ((time.perf_counter() - t) / 50 * 1000, len(linhas)))

t = time.perf_counter()
for _ in range(50):
    d.execute("SELECT * FROM t WHERE nome LIKE '%rugc%'")
print('execute total: %.3f ms' % ((time.perf_counter() - t) / 50 * 1000))
d.fechar()
