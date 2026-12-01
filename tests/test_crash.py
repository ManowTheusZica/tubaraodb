"""Teste de queda: mata o processo com SIGKILL no meio da escrita e reabre.

O banco tem que voltar legivel, sem pagina corrompida e sem commit pela metade
(todo id presente tem que estar integro). Repete varias vezes porque a janela
entre WAL e arquivo do banco e' onde o bug mora.
"""
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tubaraodb import Database

RAIZ = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("rodada", range(6))
def test_kill_9_no_meio_da_escrita(tmp_path, rodada):
    caminho = tmp_path / ("queda-%d.db" % rodada)
    processo = subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "_crash_worker.py"), str(caminho), str(RAIZ)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    marcador = Path(str(caminho) + ".pronto")
    limite = time.time() + 20
    while not marcador.exists() and time.time() < limite:
        time.sleep(0.02)
    assert marcador.exists(), "o worker nao chegou a criar a tabela"

    try:
        time.sleep(0.05 + random.random() * 0.45)
    finally:
        processo.send_signal(signal.SIGKILL)
        processo.wait(timeout=10)

    assert processo.returncode != 0

    banco = Database(caminho, sincronizar=False)
    try:
        verificacao = banco.verificar()
        assert verificacao["corrompidas"] == []

        linhas = banco.execute("SELECT * FROM t ORDER BY id").linhas
        ids = [linha["id"] for linha in linhas]
        assert ids == list(range(len(ids))), "ids com buraco ou fora de ordem"
        for linha in linhas:
            assert linha["valor"] == "linha-%d" % linha["id"], "registro meio escrito"
    finally:
        banco.fechar()


def test_wal_commita_antes_de_tocar_o_banco(tmp_path, monkeypatch):
    """Se o disco morre depois do fsync do WAL, o commit ainda esta' garantido."""
    from tubaraodb import pager as pager_mod

    caminho = tmp_path / "wal-pendente.db"
    banco = Database(caminho, sincronizar=False)
    banco.execute("CREATE TABLE t (id INT PRIMARY KEY, nome TEXT)")

    def escrever_quebrado(self, page_id, dados):
        raise OSError("disco morreu no meio do commit")

    monkeypatch.setattr(pager_mod.Pager, "escrever", escrever_quebrado)
    with pytest.raises(OSError):
        banco.execute("INSERT INTO t VALUES (1, 'só no WAL')")
    monkeypatch.undo()

    # a pagina nunca chegou no arquivo do banco, mas o WAL tem o lote commitado
    assert Path(str(caminho) + "-wal").stat().st_size > 0
    outro = Database(caminho, sincronizar=False, travar=False)
    assert outro.paginas_recuperadas >= 1
    assert outro.execute("SELECT * FROM t").linhas == [{"id": 1, "nome": "só no WAL"}]
    outro.fechar()
