"""Busca por substring: onde o TubaraoDB ganha do SQLite.

O SQLite nao consegue usar indice em LIKE '%texto%' (curinga na frente):
ele varre a tabela inteira, linha por linha, sempre. O TubaraoDB tem indice
TRIGRAM, que poda candidatos antes de tocar no heap. Com 3 letras ou mais a
consulta deixa de ser varredura.

Uso: python bench/bench_trigram.py [linhas]
"""
import os
import random
import sqlite3
import string
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tubaraodb.engine import Database  # noqa: E402

LINHAS = int(sys.argv[1]) if len(sys.argv) > 1 else 10000
TERMOS = []  # preenchido a partir dos dados: 4 letras do meio de palavras reais


def dados(n):
    random.seed(11)
    palavras = ["".join(random.choices(string.ascii_lowercase, k=random.randint(4, 9)))
                for _ in range(400)]
    return [random.choice(palavras) + " " + random.choice(palavras) for _ in range(n)]


def mediana(fn, repeticoes=9):
    fn()  # aquecimento: primeira leitura vem do disco, nao do cache de paginas
    tempos = []
    resultado = None
    for _ in range(repeticoes):
        inicio = time.perf_counter()
        resultado = fn()
        tempos.append(time.perf_counter() - inicio)
    tempos.sort()
    return tempos[len(tempos) // 2] * 1000.0, resultado


def escolher_termos(nomes, quantos=5):
    random.seed(11)
    termos = []
    for nome in random.sample(nomes, quantos * 6):
        for palavra in nome.split():
            if len(palavra) >= 6:
                inicio = random.randint(1, len(palavra) - 4)
                termo = palavra[inicio:inicio + 4]
                if termo not in termos:
                    termos.append(termo)
                    break
        if len(termos) == quantos:
            break
    return termos


def main():
    nomes = dados(LINHAS)
    termos = escolher_termos(nomes, 5)
    pasta = tempfile.mkdtemp(prefix="tri_")

    caminho = os.path.join(pasta, "tubarao.db")
    db = Database(caminho)
    inicio = time.perf_counter()
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")
    db.execute("CREATE INDEX ix_id ON t (id)")
    db.execute("CREATE INDEX ix_tri ON t USING TRIGRAM (nome)")
    db.execute("CREATE INDEX ix_big ON t USING BIGRAM (nome)")
    db.execute("BEGIN")
    for indice, nome in enumerate(nomes):
        db.execute("INSERT INTO t VALUES (%d, '%s')" % (indice, nome))
    db.execute("COMMIT")
    carga_tubarao = time.perf_counter() - inicio

    sql = os.path.join(pasta, "sqlite.db")
    con = sqlite3.connect(sql)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    inicio = time.perf_counter()
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, nome TEXT)")
    con.execute("CREATE INDEX ix_id ON t (id)")
    con.executemany("INSERT INTO t VALUES (?, ?)", list(enumerate(nomes)))
    con.commit()
    carga_sqlite = time.perf_counter() - inicio

    print("== %d linhas, termo no meio do texto (LIKE '%%x%%') ==" % LINHAS)
    print("   mediana com cache quente; a primeira leitura de cada pagina vem do disco")
    print("%-10s %12s %12s %10s %8s" % ("termo", "TubaraoDB", "SQLite", "razao", "linhas"))

    vitorias = 0
    for termo in termos:
        padrao = "%%%s%%" % termo
        ms_t, res_t = mediana(lambda: db.execute("SELECT * FROM t WHERE nome LIKE '%s'" % padrao))
        ms_s, res_s = mediana(lambda: con.execute("SELECT * FROM t WHERE nome LIKE ?", (padrao,)).fetchall())
        assert len(res_t.linhas) == len(res_s), (termo, len(res_t.linhas), len(res_s))
        razao = ms_s / ms_t
        vitorias += 1 if razao >= 1 else 0
        print("%-10s %10.2f ms %10.2f ms %9.1fx %8d" % (termo, ms_t, ms_s, razao, len(res_s)))

    ms_t, _ = mediana(lambda: db.execute("SELECT * FROM t WHERE nome LIKE '%zzzzzzz%'"))
    ms_s, _ = mediana(lambda: con.execute("SELECT * FROM t WHERE nome LIKE ?", ("%zzzzzzz%",)).fetchall())
    print("%-10s %10.2f ms %10.2f ms %9.1fx %8d" % ("sem match", ms_t, ms_s, ms_s / ms_t, 0))

    letras2 = []
    for palavra in nomes[:400]:
        for i in range(len(palavra) - 1):
            par = palavra[i:i + 2]
            if par.isalpha() and par not in letras2:
                letras2.append(par)
        if len(letras2) >= 3:
            break
    print("\n== 2 letras (trigram nao ajuda; BIGRAM indexa o par) ==")
    for termo in letras2[:3]:
        padrao = "%%%s%%" % termo
        ms_t, res_t = mediana(lambda: db.execute("SELECT * FROM t WHERE nome LIKE '%s'" % padrao))
        ms_s, res_s = mediana(lambda: con.execute("SELECT * FROM t WHERE nome LIKE ?", (padrao,)).fetchall())
        print("%-10s %10.2f ms %10.2f ms %9.1fx %8d" % ("%" + termo + "%", ms_t, ms_s, ms_s / ms_t, len(res_s)))

    print("\ncarga inicial: TubaraoDB %.1fs | SQLite %.1fs (indice TRIGRAM custa na escrita)"
          % (carga_tubarao, carga_sqlite))
    print("vitorias do TubaraoDB nas buscas: %d/%d" % (vitorias, len(termos)))
    db.fechar()
    con.close()


if __name__ == "__main__":
    main()
