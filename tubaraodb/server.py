"""API HTTP minima em cima do motor: stdlib pura, sem framework.

    python -m tubaraodb.server banco.db --porta 8000

    GET  /health          -> {"status": "ok", "versao": ...}
    GET  /stats           -> tamanho, paginas, linhas por tabela
    GET  /schema          -> estrutura de todas as tabelas
    POST /sql {"sql": ""} -> {"columns": [...], "rows": [...], "rows_affected": n, "ms": ...}
    GET  /                -> playground (HTML)

Um lock global serializa os comandos: o motor nao e' thread-safe e fingir que e'
seria pior do que admitir a fila.
"""
from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional, Tuple

from .engine import Database, ErroSQL
from .parser import ErroSintaxe, dividir_comandos
from .version import __version__

AQUI = Path(__file__).resolve().parent
PLAYGROUND = AQUI / "static" / "playground.html"


class Estado:
    def __init__(self, caminho: str):
        self.db = Database(caminho)
        self.trava = threading.Lock()


def criar_handler(estado: Estado):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TubaraoDB/" + __version__

        def _json(self, codigo: int, corpo: dict) -> None:
            dados = json.dumps(corpo, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(dados)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(dados)

        def _html(self) -> None:
            if not PLAYGROUND.exists():
                self._json(404, {"erro": "playground nao encontrado"})
                return
            dados = PLAYGROUND.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def log_message(self, formato, *args):  # silencio no stderr
            return

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.end_headers()

        def do_GET(self) -> None:
            rota = self.path.split("?")[0]
            if rota in ("/", "/index.html"):
                self._html()
                return
            if rota == "/health":
                self._json(200, {"status": "ok", "versao": __version__})
                return
            if rota == "/stats":
                with estado.trava:
                    self._json(200, estado.db.estatisticas())
                return
            if rota == "/schema":
                with estado.trava:
                    tabelas = {}
                    for nome in estado.db.tabelas():
                        tabelas[nome] = estado.db.schema(nome)
                self._json(200, {"tabelas": tabelas})
                return
            self._json(404, {"erro": "rota nao encontrada"})

        def do_POST(self) -> None:
            if self.path.split("?")[0] != "/sql":
                self._json(404, {"erro": "rota nao encontrada"})
                return
            try:
                tamanho = int(self.headers.get("Content-Length") or 0)
                corpo = json.loads(self.rfile.read(tamanho).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._json(400, {"erro": "JSON invalido"})
                return

            sql = (corpo.get("sql") or "").strip()
            if not sql:
                self._json(400, {"erro": "campo 'sql' vazio"})
                return

            comandos = dividir_comandos(sql)
            if not comandos:
                self._json(400, {"erro": "nenhum comando encontrado"})
                return

            try:
                with estado.trava:
                    resultados = [estado.db.execute(comando) for comando in comandos]
            except (ErroSQL, ErroSintaxe) as exc:
                self._json(400, {"erro": str(exc)})
                return
            except Exception as exc:  # pragma: no cover - erro interno
                self._json(500, {"erro": "erro interno: %s" % exc})
                return

            corpo = resultados[-1].para_dict()
            corpo["executed"] = len(resultados)
            self._json(200, corpo)

    return Handler


def servir(caminho: str, porta: int = 8000, host: str = "127.0.0.1") -> None:
    estado = Estado(caminho)
    servidor = ThreadingHTTPServer((host, porta), criar_handler(estado))
    print("TubaraoDB %s em http://%s:%d (arquivo %s)" % (__version__, host, porta, caminho))
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nfechando...")
    finally:
        servidor.server_close()
        estado.db.fechar()


def main(argv: Optional[Tuple[str, ...]] = None) -> int:
    parser = argparse.ArgumentParser(description="API HTTP do TubaraoDB")
    parser.add_argument("banco", nargs="?", default="tubarao.db")
    parser.add_argument("--porta", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(list(argv) if argv is not None else None)
    servir(args.banco, args.porta, args.host)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
