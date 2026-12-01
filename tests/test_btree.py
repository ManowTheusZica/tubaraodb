import random

from tubaraodb.btree import ArvoreB
from tubaraodb.chaves import codificar, compor
from tubaraodb.pager import Pager


def _arvore(tmp_path, nome="bt.db"):
    pager = Pager(tmp_path / nome)
    arvore, _raiz = ArvoreB.criar(pager, {})
    return pager, arvore


def _k(valor):
    return codificar(valor, "INT")


def _despejar(pager, sujos):
    for page_id, dados in sujos.items():
        pager.escrever(page_id, bytearray(dados))
    pager.sincronizar()
    sujos.clear()


def test_inserir_e_buscar(tmp_path):
    pager, arvore = _arvore(tmp_path)
    assert arvore.inserir(_k(10), 100) is True
    assert arvore.buscar(_k(10)) == 100
    assert arvore.buscar(_k(11)) is None
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_chave_duplicada_e_rejeitada(tmp_path):
    pager, arvore = _arvore(tmp_path)
    assert arvore.inserir(_k(5), 1) is True
    assert arvore.inserir(_k(5), 2) is False
    assert arvore.buscar(_k(5)) == 1
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_split_da_raiz_aumenta_altura(tmp_path):
    pager, arvore = _arvore(tmp_path)
    for valor in range(1200):
        arvore.inserir(_k(valor), valor + 1)
    assert arvore.altura() >= 2
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_muitas_chaves_sequenciais(tmp_path):
    pager, arvore = _arvore(tmp_path)
    for valor in range(1000):
        assert arvore.inserir(_k(valor), valor + 1)
    assert len(arvore.todos()) == 1000
    for valor in (0, 1, 500, 999):
        assert arvore.buscar(_k(valor)) == valor + 1
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_ordem_aleatoria(tmp_path):
    pager, arvore = _arvore(tmp_path)
    valores = list(range(800))
    random.Random(3).shuffle(valores)
    for valor in valores:
        arvore.inserir(_k(valor), valor + 1)
    pares = arvore.todos()
    assert [c for c, _r in pares] == sorted(c for c, _r in pares)
    assert len(pares) == 800
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_faixa_respeita_limites(tmp_path):
    pager, arvore = _arvore(tmp_path)
    for valor in range(200):
        arvore.inserir(_k(valor), valor + 1)
    faixa = arvore.faixa(_k(50), _k(60))
    assert len(faixa) == 11
    assert faixa[0][0] == _k(50)
    assert faixa[-1][0] == _k(60)
    assert arvore.faixa(_k(1000), None) == []
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_busca_por_prefixo_de_indice_secundario(tmp_path):
    pager, arvore = _arvore(tmp_path)
    # mesmo valor, rids diferentes: a chave fisica e' valor + rid
    for rid in (7, 9, 11):
        arvore.inserir(compor(_k(42), rid), rid)
    assert arvore.buscar_todos(_k(42)) == [7, 9, 11]
    arvore.remover(compor(_k(42), 9))
    assert arvore.buscar_todos(_k(42)) == [7, 11]
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_chave_texto(tmp_path):
    pager, arvore = _arvore(tmp_path)
    for rid, nome in enumerate(["ana", "bruno", "carla", "davi", "edu"], start=1):
        arvore.inserir(compor(codificar(nome, "TEXT"), rid), rid)
    assert arvore.buscar_todos(codificar("carla", "TEXT")) == [3]
    faixa = arvore.faixa(codificar("b", "TEXT"), codificar("d", "TEXT"))
    assert [c for c, _r in faixa] == sorted(c for c, _r in faixa)
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_remover(tmp_path):
    pager, arvore = _arvore(tmp_path)
    for valor in range(40):
        arvore.inserir(_k(valor), valor + 1)
    assert arvore.remover(_k(10)) is True
    assert arvore.buscar(_k(10)) is None
    assert arvore.remover(_k(999)) is False
    assert len(arvore.todos()) == 39
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_remover_tudo(tmp_path):
    pager, arvore = _arvore(tmp_path)
    for valor in range(300):
        arvore.inserir(_k(valor), valor + 1)
    for valor in range(300):
        assert arvore.remover(_k(valor)) is True
    assert arvore.todos() == []
    # reinserir depois de esvaziar continua funcionando
    arvore.inserir(_k(1), 1)
    assert arvore.buscar(_k(1)) == 1
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_remocao_parcial_mantem_integridade(tmp_path):
    """O caso que separa B+tree de lista: remover metade nao pode perder chave."""
    pager, arvore = _arvore(tmp_path)
    valores = list(range(1200))
    for valor in valores:
        arvore.inserir(_k(valor), valor + 1)
    random.Random(11).shuffle(valores)
    removidos = set(valores[:700])
    for valor in removidos:
        assert arvore.remover(_k(valor)) is True
    restantes = [valor for valor in range(1200) if valor not in removidos]
    assert len(arvore.todos()) == len(restantes)
    for valor in restantes[::37]:
        assert arvore.buscar(_k(valor)) == valor + 1
    _despejar(pager, arvore.sujos)
    pager.fechar()


def test_persistencia_entre_aberturas(tmp_path):
    pager, arvore = _arvore(tmp_path)
    for valor in range(50):
        arvore.inserir(_k(valor), valor + 1)
    raiz = arvore.raiz
    _despejar(pager, arvore.sujos)
    pager.fechar()

    pager2 = Pager(tmp_path / "bt.db")
    arvore2 = ArvoreB(pager2, raiz, {})
    assert arvore2.buscar(_k(7)) == 8
    assert len(arvore2.todos()) == 50
    pager2.fechar()


def test_chaves_negativas_e_grandes(tmp_path):
    pager, arvore = _arvore(tmp_path)
    valores = [-(2 ** 40), -1000, -1, 0, 1, 1000, 2 ** 40]
    for valor in valores:
        arvore.inserir(_k(valor), 1)
    assert [c for c, _r in arvore.todos()] == sorted(_k(valor) for valor in valores)
    _despejar(pager, arvore.sujos)
    pager.fechar()
