"""Processo que escreve sem parar, para o teste de queda (kill -9).

Cria a tabela, avisa o pai com um arquivo marcador e entra em loop de INSERT.
"""
import os
import sys

sys.path.insert(0, sys.argv[2])

from tubaraodb import Database  # noqa: E402

caminho = sys.argv[1]
db = Database(caminho, sincronizar=True)
db.execute("CREATE TABLE IF NOT EXISTS t (id INT PRIMARY KEY, valor TEXT)")

with open(caminho + ".pronto", "w") as marcador:
    marcador.write("1")

indice = 0
while True:
    db.execute("INSERT INTO t VALUES (%d, 'linha-%d')" % (indice, indice))
    indice += 1
