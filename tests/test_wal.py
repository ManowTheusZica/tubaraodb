from tubaraodb.pager import PAGE_SIZE, Pager, pagina_nova
from tubaraodb.wal import CABECALHO_TAM, WAL


def _wal(tmp_path, nome="x.db"):
    caminho = tmp_path / nome
    pager = Pager(caminho)
    wal = WAL(str(caminho) + "-wal", PAGE_SIZE)
    return pager, wal


def test_registrar_e_recuperar(tmp_path):
    pager, wal = _wal(tmp_path)
    page_id = pager.alocar()
    dados = pagina_nova(PAGE_SIZE)
    dados[50:54] = b"redo"
    wal.registrar_lote({page_id: dados})

    # simula queda: a pagina nunca chegou no arquivo do banco
    pager2 = Pager(tmp_path / "x.db")
    aplicadas = WAL(str(tmp_path / "x.db") + "-wal", PAGE_SIZE).recuperar(pager2)
    assert aplicadas == 1
    assert bytes(pager2.ler(page_id)[50:54]) == b"redo"
    pager2.fechar()


def test_registro_truncado_para_a_recuperacao(tmp_path):
    pager, wal = _wal(tmp_path)
    page_id = pager.alocar()
    wal.registrar_lote({page_id: pagina_nova(PAGE_SIZE)})
    wal.fechar()

    caminho_wal = str(tmp_path / "x.db") + "-wal"
    with open(caminho_wal, "r+b") as arquivo:
        arquivo.truncate(CABECALHO_TAM + 100)  # corte no meio da imagem

    pager2 = Pager(tmp_path / "x.db")
    aplicadas = WAL(caminho_wal, PAGE_SIZE).recuperar(pager2)
    assert aplicadas == 0
    pager2.fechar()


def test_crc_quebrado_no_wal_e_ignorado(tmp_path):
    pager, wal = _wal(tmp_path)
    page_id = pager.alocar()
    wal.registrar_lote({page_id: pagina_nova(PAGE_SIZE)})
    wal.fechar()

    caminho_wal = str(tmp_path / "x.db") + "-wal"
    with open(caminho_wal, "r+b") as arquivo:
        arquivo.seek(CABECALHO_TAM + 10)
        arquivo.write(b"\x42")

    pager2 = Pager(tmp_path / "x.db")
    aplicadas = WAL(caminho_wal, PAGE_SIZE).recuperar(pager2)
    assert aplicadas == 0
    pager2.fechar()


def test_duas_gravacoes_da_mesma_pagina_ultima_vence(tmp_path):
    pager, wal = _wal(tmp_path)
    page_id = pager.alocar()
    primeira = pagina_nova(PAGE_SIZE)
    primeira[10:12] = b"aa"
    segunda = pagina_nova(PAGE_SIZE)
    segunda[10:12] = b"bb"

    wal.registrar_lote({page_id: primeira})
    wal.registrar_lote({page_id: segunda})
    wal.fechar()

    pager2 = Pager(tmp_path / "x.db")
    WAL(str(tmp_path / "x.db") + "-wal", PAGE_SIZE).recuperar(pager2)
    assert bytes(pager2.ler(page_id)[10:12]) == b"bb"
    pager2.fechar()


def test_limpar_esvazia_o_wal(tmp_path):
    pager, wal = _wal(tmp_path)
    page_id = pager.alocar()
    wal.registrar_lote({page_id: pagina_nova(PAGE_SIZE)})
    assert wal.bytes_escritos > 0
    wal.limpar()
    assert wal.bytes_escritos == 0
    assert list(wal.registros()) == []
