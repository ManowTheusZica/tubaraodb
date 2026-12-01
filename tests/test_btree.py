import random

from tubaraodb.btree import ArvoreB
from tubaraodb.pager import Pager


def _arvore(tmp_path, nome="bt.db"):
    pager = Pager(tmp_path / nome)
    sujos = {}
    arvore, _raiz = ArvoreB.criar(pager, sujos)
    return pager, arvore, sujos


def _despejar(pager, sujos):
    for page_id, dados in sujos.items():
        pager.escrever(page_id, bytearray(dados))
    pager.sincronizar()
    sujos.clear()


def test_inserir_e_buscar(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    assert arvore.inserir(10, 100) is True
    assert arvore.buscar(10) == 100
    assert arvore.buscar(11) is None
    _despejar(pager, sujos)
    pager.fechar()


def test_chave_duplicada_e_rejeitada(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    assert arvore.inserir(5, 1) is True
    assert arvore.inserir(5, 2) is False
    assert arvore.buscar(5) == 1
    _despejar(pager, sujos)
    pager.fechar()


def test_split_da_raiz_aumenta_altura(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    assert arvore.altura() == 1
    for chave in range(600):
        arvore.inserir(chave, chave)
    assert arvore.altura() >= 2
    _despejar(pager, sujos)
    pager.fechar()


def test_muitas_chaves_sequenciais(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    total = 2000
    for chave in range(total):
        assert arvore.inserir(chave, chave * 2) is True
    assert arvore.contar_entradas() == total
    for chave in range(total):
        assert arvore.buscar(chave) == chave * 2
    _despejar(pager, sujos)
    pager.fechar()


def test_ordem_aleatoria(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    chaves = list(range(1500))
    random.shuffle(chaves)
    for chave in chaves:
        arvore.inserir(chave, chave + 1)
    assert arvore.contar_entradas() == 1500
    for chave in range(1500):
        assert arvore.buscar(chave) == chave + 1
    _despejar(pager, sujos)
    pager.fechar()


def test_faixa_respeita_limites(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    for chave in range(500):
        arvore.inserir(chave, chave)
    pares = arvore.faixa(100, 199)
    assert [chave for chave, _ in pares] == list(range(100, 200))
    assert arvore.faixa(600, 700) == []
    assert arvore.faixa(10, 5) == []
    _despejar(pager, sujos)
    pager.fechar()


def test_remover(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    for chave in range(400):
        arvore.inserir(chave, chave)
    assert arvore.remover(200) is True
    assert arvore.remover(200) is False
    assert arvore.buscar(200) is None
    assert arvore.contar_entradas() == 399
    assert arvore.buscar(201) == 201
    _despejar(pager, sujos)
    pager.fechar()


def test_remover_tudo(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    for chave in range(300):
        arvore.inserir(chave, chave)
    for chave in range(300):
        assert arvore.remover(chave) is True
    assert arvore.contar_entradas() == 0
    assert arvore.faixa(0, 1000) == []
    _despejar(pager, sujos)
    pager.fechar()


def test_persistencia_entre_aberturas(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    for chave in range(800):
        arvore.inserir(chave, chave * 3)
    _despejar(pager, sujos)
    raiz = arvore.raiz
    pager.fechar()

    pager2 = Pager(tmp_path / "bt.db")
    arvore2 = ArvoreB(pager2, raiz, {})
    assert arvore2.buscar(799) == 2397
    assert arvore2.contar_entradas() == 800
    pager2.fechar()


def test_chaves_negativas_e_grandes(tmp_path):
    pager, arvore, sujos = _arvore(tmp_path)
    chaves = [-(2 ** 40), -1, 0, 1, 2 ** 40]
    for chave in chaves:
        assert arvore.inserir(chave, chave) is True
    for chave in chaves:
        assert arvore.buscar(chave) == chave
    _despejar(pager, sujos)
    pager.fechar()
