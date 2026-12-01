import cProfile
import io
import pstats
import sys

sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database

d = Database('/tmp/rep.db')
for _ in range(5):
    d.execute("SELECT * FROM t WHERE nome LIKE '%rugc%'")

pr = cProfile.Profile()
pr.enable()
for _ in range(50):
    d.execute("SELECT * FROM t WHERE nome LIKE '%rugc%'")
pr.disable()
s = io.StringIO()
pstats.Stats(pr, stream=s).sort_stats('tottime').print_stats(12)
print(s.getvalue()[:2400])
d.fechar()
