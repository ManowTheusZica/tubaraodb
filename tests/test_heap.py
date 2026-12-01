import pytest

from tubaraodb.heap import PaginaCheia, PaginaHeap, Tabela
from tubaraodb.pager import PAGE_SIZE, Pager, pagina_nova


def _pagina(tmp_path):
    pager = Pager(tmp_path / "heap.db")
    return pager, PaginaHeap.nova(pager)


def test_inserir_ler_e_remover(tmp_path):
    pager, pagina = _pagina(tmp_path)
    slot = pagina.inserir(b"primeiro")
    assert pagina.ler(slot) == b"primeiro"
    assert pagina.remover(slot) is True
    assert pagina.ler(slot) is None
    assert pagina.remover(slot) is False
    pager.fechar()


def test_slot_inexistente_devolve_none(tmp_path):
    pager, pagina = _pagina(tmp_path)
    assert pagina.ler(0) is None
    assert pagina.ler(-1) is None
    pager.fechar()


def test_compactacao_reaproveita_espaco(tmp_path):
    pager, pagina = _pagina(tmp_path)
    slots = [pagina.inserir(b"x" * 500) for _ in range(6)]
    for slot in slots:
        pagina.remover(slot)
    antes = pagina.livres()
    pagina.compactar()
    assert pagina.livres() >= antes
    assert list(pagina.itens()) == []
    pager.fechar()


def test_pagina_cheia(tmp_path):
    pager, pagina = _pagina(tmp_path)
    inseridos = 0
    with pytest.raises(PaginaCheia):
        while True:
            pagina.inserir(b"y" * 900)
            inseridos += 1
    assert inseridos >= 3
    pager.fechar()


def test_registro_vazio_e_rejeitado(tmp_path):
    pager, pagina = _pagina(tmp_path)
    with pytest.raises(ValueError):
        pagina.inserir(b"")
    pager.fechar()


def _tabela(tmp_path, nome="t.db"):
    pager = Pager(tmp_path / nome)
    raiz = pager.alocar()
    pager.escrever(raiz, pagina_nova(PAGE_SIZE))
    meta = {"nome": "t", "heap_root": raiz, "last_page": raiz, "next_rid": 1, "colunas": []}
    return pager, Tabela(pager, meta)


def test_tabela_encadeia_paginas(tmp_path):
    pager, tabela = _tabela(tmp_path)
    for indice in range(120):
        tabela.inserir({"n": indice, "texto": "z" * 200})
    registros = list(tabela.registros())
    assert len(registros) == 120
    assert pager.n_paginas > 3
    assert tabela.contar() == 120
    pager.fechar()


def test_atualizar_troca_o_conteudo(tmp_path):
    pager, tabela = _tabela(tmp_path)
    rid = tabela.inserir({"nome": "antes"})
    assert tabela.atualizar(rid, {"nome": "depois"}) is True
    linhas = [linha for _rid, linha in tabela.registros()]
    assert [linha["nome"] for linha in linhas] == ["depois"]
    pager.fechar()


def test_remover_por_rid(tmp_path):
    pager, tabela = _tabela(tmp_path)
    rid = tabela.inserir({"nome": "some"})
    assert tabela.remover(rid) is True
    assert tabela.remover(rid) is False
    assert tabela.contar() == 0
    pager.fechar()


def test_registro_maior_que_pagina(tmp_path):
    pager, tabela = _tabela(tmp_path)
    with pytest.raises(PaginaCheia):
        tabela.inserir({"grande": "a" * 5000})
    pager.fechar()


def test_rid_e_posicao_fisica(tmp_path):
    pager, tabela = _tabela(tmp_path)
    primeiro = tabela.inserir({"a": 1})
    segundo = tabela.inserir({"a": 2})
    assert primeiro == (raiz_do_meta(tabela) << 16) | 0
    assert segundo == (raiz_do_meta(tabela) << 16) | 1
    assert tabela.ler_rid(primeiro)["a"] == 1
    assert tabela.ler_rid(segundo)["a"] == 2
    pager.fechar()


def raiz_do_meta(tabela):
    return tabela.meta["heap_root"]
