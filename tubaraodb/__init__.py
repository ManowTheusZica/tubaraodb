"""TubaraoDB: banco de dados relacional de brinquedo, escrito do zero.

Nao e' wrapper de SQLite. Tem paginacao propria com checksum, WAL fisico com
recuperacao no boot, slotted pages, catalogo, parser SQL por descida recursiva e
executor com varredura sequencial.
"""
from .engine import Database, ErroSQL, Resultado
from .parser import ErroSintaxe, parse

from .version import __version__

__all__ = ["Database", "ErroSQL", "ErroSintaxe", "Resultado", "parse", "__version__"]
