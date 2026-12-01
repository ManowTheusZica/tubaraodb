import cProfile
import io
import os
import pstats
import sys

sys.path.insert(0, '/opt/data/projetos/tubaraodb')
from tubaraodb.engine import Database

d = Database('/tmp/like.db')
pr = cProfile.Profile()
pr.enable()
for _ in range(20):
    d.execute("SELECT * FROM t WHERE nome LIKE '%rugc%'")
pr.disable()
s = io.StringIO()
pstats.Stats(pr, stream=s).sort_stats('tottime').print_stats(14)
print(s.getvalue()[:2600])
d.fechar()
