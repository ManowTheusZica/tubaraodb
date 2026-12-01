import struct

import pytest

from tubaraodb.pager import (
    MAGIC,
    PAGE_SIZE,
    PAGINA_CABECALHO,
    DatabaseInvalido,
    PageCorrompida,
    Pager,
    checar_pagina,
    pagina_nova,
    paginas_inteiras,
)


def test_banco_novo_comeca_com_cabecalho_e_catalogo(tmp_path):
    caminho = tmp_path / "a.db"
    pager = Pager(caminho)
    assert pager.n_paginas == 2
    assert pager.page_size == PAGE_SIZE
    dados = pager.ler(PAGINA_CABECALHO)
    magic, page_size, n_paginas, _lsn = struct.unpack("<8sIIQ", bytes(dados[4:28]))
    assert magic == MAGIC
    assert page_size == PAGE_SIZE
    assert n_paginas == 2
    pager.fechar()


def test_escrita_e_leitura_de_pagina(tmp_path):
    pager = Pager(tmp_path / "b.db")
    page_id = pager.alocar()
    dados = pagina_nova(PAGE_SIZE)
    dados[100:105] = b"hello"
    pager.escrever(page_id, dados)
    pager.sincronizar()

    lido = pager.ler(page_id)
    assert bytes(lido[100:105]) == b"hello"
    assert checar_pagina(lido)
    pager.fechar()


def test_pagina_corrompida_levanta_erro(tmp_path):
    caminho = tmp_path / "c.db"
    pager = Pager(caminho)
    page_id = pager.alocar()
    pager.escrever(page_id, pagina_nova(PAGE_SIZE))
    pager.fechar()

    with open(caminho, "r+b") as arquivo:
        arquivo.seek(page_id * PAGE_SIZE + 200)
        arquivo.write(b"\xff\xff\xff")

    pager = Pager(caminho)
    with pytest.raises(PageCorrompida):
        pager.ler(page_id)
    pager.fechar()


def test_magic_invalido_e_recusado(tmp_path):
    caminho = tmp_path / "d.db"
    caminho.write_bytes(bytearray(4096 * 2))
    with pytest.raises(DatabaseInvalido):
        Pager(caminho)


def test_page_size_diferente_e_recusado(tmp_path):
    caminho = tmp_path / "e.db"
    pager = Pager(caminho)
    pager.fechar()
    with pytest.raises(DatabaseInvalido):
        Pager(caminho, page_size=1024)


def test_leitura_fora_do_arquivo(tmp_path):
    pager = Pager(tmp_path / "f.db")
    with pytest.raises(IndexError):
        pager.ler(99)
    pager.fechar()


def test_cabecalho_bytes_reflete_contador(tmp_path):
    pager = Pager(tmp_path / "g.db")
    pager.alocar()
    dados = pager.cabecalho_bytes()
    _, _, n_paginas, _ = struct.unpack("<8sIIQ", bytes(dados[4:28]))
    assert n_paginas == 3
    assert checar_pagina(dados)
    pager.fechar()


def test_paginas_inteiras_lista_so_as_boas(tmp_path):
    caminho = tmp_path / "h.db"
    pager = Pager(caminho)
    page_id = pager.alocar()
    pager.escrever(page_id, pagina_nova(PAGE_SIZE))
    pager.fechar()

    with open(caminho, "r+b") as arquivo:
        arquivo.seek(page_id * PAGE_SIZE + 10)
        arquivo.write(b"\x00\x01\x02")

    boas = paginas_inteiras(caminho)
    assert PAGINA_CABECALHO in boas
    assert page_id not in boas
